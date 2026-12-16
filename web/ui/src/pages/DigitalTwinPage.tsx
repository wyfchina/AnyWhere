import { useMutation, useQuery } from '@tanstack/react-query'
import type { EChartsOption } from 'echarts'
import {
  Activity,
  AlertTriangle,
  ArrowRight,
  CheckCircle2,
  FastForward,
  Flame,
  Plus,
  Radar,
  ShieldAlert,
  Sparkles,
  Trash2,
  Upload,
} from 'lucide-react'
import { useMemo, useRef, useState } from 'react'
import { apiClient } from '../api/client'
import type {
  CountermeasureOutcome,
  EvaluateCountermeasuresResponse,
  InTransitShipmentRecord,
  InventorySnapshotRecord,
  OperationalSnapshot,
  ProjectItem,
  RollingForecastResponse,
  ScenarioNode,
  TwinAlert,
  WipOrderRecord,
} from '../api/types'
import { EChartBox } from '../components/EChartBox'
import { KpiCard } from '../components/KpiCard'
import { useWorkspaceStore } from '../store/workspaceStore'

interface DigitalTwinPageProps {
  project: ProjectItem | undefined
  scenarios: ScenarioNode[]
  onRefreshAll: () => void
}

type SnapshotTab = 'inventory' | 'in_transit' | 'wip_orders' | 'events'
type ChartTab = 'inventory_cov' | 'line_load'

const SEVERITY_BADGE: Record<TwinAlert['severity'], string> = {
  CRITICAL: 'bg-[var(--danger-soft)] text-[var(--danger)]',
  WARNING: 'bg-[var(--warning-soft)] text-[var(--warning)]',
  INFO: 'bg-[var(--accent-primary-soft)] text-[var(--accent-primary)]',
}

const LIFECYCLE_BADGE: Record<TwinAlert['lifecycle_status'], string> = {
  NEW: 'bg-[var(--accent-primary-soft)] text-[var(--accent-primary)]',
  PERSISTING: 'bg-[var(--bg-surface-muted)] text-[var(--text-secondary)]',
  ESCALATED: 'bg-[var(--danger-soft)] text-[var(--danger)]',
  RESOLVED: 'bg-[var(--positive-soft)] text-[var(--positive)]',
}

const ALERT_TYPE_LABELS: Record<TwinAlert['alert_type'], string> = {
  SAFETY_STOCK_BREACH: '安全库存击穿',
  CUSTOMER_OTIF_RISK: '客户 OTIF 风险',
  LINE_OVERLOAD: '产线过载失衡',
  DOCK_QUEUE_OVERFLOW: '月台排队溢出',
  SUPPLY_DISRUPTION_WINDOW: '供应断供窗口',
}

function addDaysIsoDate(dateStr: string, days: number): string {
  const clean = dateStr.slice(0, 10)
  const dt = new Date(`${clean}T00:00:00Z`)
  if (Number.isNaN(dt.getTime())) return '2027-01-11'
  dt.setUTCDate(dt.getUTCDate() + days)
  return dt.toISOString().slice(0, 10)
}

function asNum(v: unknown, fallback = 0): number {
  const n = Number(v)
  return Number.isFinite(n) ? n : fallback
}

export function DigitalTwinPage({
  project,
  scenarios,
  onRefreshAll,
}: DigitalTwinPageProps) {
  const { theme, pushToast } = useWorkspaceStore()
  const isDark = theme === 'dark'
  const gridColor = isDark ? '#1f2937' : '#e5e7eb'
  const textColor = isDark ? '#94a3b8' : '#475569'
  const fileInputRef = useRef<HTMLInputElement | null>(null)

  const defaultScenario =
    scenarios.find((s) => !s.parent_scenario_id)?.scenario_id ?? scenarios[0]?.scenario_id ?? ''
  const [scenarioId, setScenarioId] = useState<string>('')
  const effectiveScenarioId = scenarioId || defaultScenario

  const defaultAsOfDate = (project?.horizon_start || '2027-01-04').slice(0, 10)
  const [snapshotId, setSnapshotId] = useState<string>('SNAP_W01')
  const [asOfDate, setAsOfDate] = useState<string>('')
  const effectiveAsOfDate = asOfDate || defaultAsOfDate

  const [horizonWeeks, setHorizonWeeks] = useState<number>(4)
  const [maxIters, setMaxIters] = useState<number>(2)
  const [persistRun, setPersistRun] = useState<boolean>(false)
  const [periodCounter, setPeriodCounter] = useState<number>(1)

  const [invRows, setInvRows] = useState<InventorySnapshotRecord[]>([])
  const [inTransitRows, setInTransitRows] = useState<InTransitShipmentRecord[]>([])
  const [wipRows, setWipRows] = useState<WipOrderRecord[]>([])
  const [eventRows, setEventRows] = useState<Array<Record<string, unknown>>>([])
  const [snapshotTab, setSnapshotTab] = useState<SnapshotTab>('inventory')
  const [chartTab, setChartTab] = useState<ChartTab>('inventory_cov')
  const [onlyBreachRows, setOnlyBreachRows] = useState<boolean>(false)

  const [forecastRes, setForecastRes] = useState<RollingForecastResponse | null>(null)
  const [prevAlerts, setPrevAlerts] = useState<TwinAlert[]>([])
  const [tradeoffRes, setTradeoffRes] = useState<EvaluateCountermeasuresResponse | null>(null)

  // 动态加载主数据下拉选项（严格零案例硬编码）
  const sitesQuery = useQuery({
    queryKey: ['twin-meta-sites', project?.project_id, effectiveScenarioId],
    queryFn: () =>
      apiClient.getTablePreview(project!.project_id, effectiveScenarioId, 'sites', 0, 200),
    enabled: Boolean(project && effectiveScenarioId),
  })
  const productsQuery = useQuery({
    queryKey: ['twin-meta-products', project?.project_id, effectiveScenarioId],
    queryFn: () =>
      apiClient.getTablePreview(project!.project_id, effectiveScenarioId, 'products', 0, 200),
    enabled: Boolean(project && effectiveScenarioId),
  })
  const invPoliciesQuery = useQuery({
    queryKey: ['twin-meta-invpol', project?.project_id, effectiveScenarioId],
    queryFn: () =>
      apiClient.getTablePreview(
        project!.project_id,
        effectiveScenarioId,
        'inventory_policies',
        0,
        300,
      ),
    enabled: Boolean(project && effectiveScenarioId),
  })
  const suppliersQuery = useQuery({
    queryKey: ['twin-meta-sup', project?.project_id, effectiveScenarioId],
    queryFn: () =>
      apiClient.getTablePreview(
        project!.project_id,
        effectiveScenarioId,
        'supplier_catalog',
        0,
        200,
      ),
    enabled: Boolean(project && effectiveScenarioId),
  })
  const linesQuery = useQuery({
    queryKey: ['twin-meta-lines', project?.project_id, effectiveScenarioId],
    queryFn: () =>
      apiClient.getTablePreview(
        project!.project_id,
        effectiveScenarioId,
        'production_lines',
        0,
        200,
      ),
    enabled: Boolean(project && effectiveScenarioId),
  })
  const bomQuery = useQuery({
    queryKey: ['twin-meta-bom', project?.project_id, effectiveScenarioId],
    queryFn: () =>
      apiClient.getTablePreview(project!.project_id, effectiveScenarioId, 'bom', 0, 200),
    enabled: Boolean(project && effectiveScenarioId),
  })

  const sites = useMemo(() => sitesQuery.data?.rows ?? [], [sitesQuery.data])
  const products = useMemo(() => productsQuery.data?.rows ?? [], [productsQuery.data])
  const invPolicies = useMemo(() => invPoliciesQuery.data?.rows ?? [], [invPoliciesQuery.data])
  const suppliers = useMemo(() => suppliersQuery.data?.rows ?? [], [suppliersQuery.data])
  const lines = useMemo(() => linesQuery.data?.rows ?? [], [linesQuery.data])
  const bomRows = useMemo(() => bomQuery.data?.rows ?? [], [bomQuery.data])

  const dcSites = useMemo(
    () =>
      sites.filter(
        (s) => String(s.site_type) === 'DC' || String(s.site_type) === 'CROSS_DOCK',
      ),
    [sites],
  )
  const factorySites = useMemo(
    () => sites.filter((s) => String(s.site_type) === 'FACTORY'),
    [sites],
  )
  const finishedSkuIds = useMemo(() => {
    const bomFin = Array.from(
      new Set(bomRows.map((b) => String(b.finished_sku_id || '')).filter(Boolean)),
    )
    if (bomFin.length > 0) return bomFin
    return products.map((p) => String(p.sku_id)).filter(Boolean)
  }, [bomRows, products])
  const rawSkuIds = useMemo(() => {
    const comp = Array.from(
      new Set(bomRows.map((b) => String(b.component_sku_id || '')).filter(Boolean)),
    )
    if (comp.length > 0) return comp
    return products.map((p) => String(p.sku_id)).filter(Boolean)
  }, [bomRows, products])

  const buildSnapshotPayload = (
    overrideId?: string,
    overrideDate?: string,
  ): OperationalSnapshot => ({
    snapshot_id: overrideId ?? snapshotId,
    as_of: `${(overrideDate ?? effectiveAsOfDate).slice(0, 10)}T08:00:00`,
    horizon_weeks: horizonWeeks,
    inventory: invRows,
    in_transit: inTransitRows,
    wip_orders: wipRows,
    active_events: eventRows,
    notes: 'Web UI 滚动演练快照',
  })

  const forecastMutation = useMutation({
    mutationFn: (vars: { snapshot: OperationalSnapshot; previousAlerts: TwinAlert[] }) =>
      apiClient.runTwinRollingForecast({
        project_id: project!.project_id,
        scenario_id: effectiveScenarioId,
        snapshot: vars.snapshot,
        previous_alerts: vars.previousAlerts,
        max_iters: maxIters,
        seed: 42,
        persist: persistRun,
      }),
    onSuccess: (res) => {
      setForecastRes(res)
      setTradeoffRes(null)
      if (persistRun) {
        onRefreshAll()
      }
      const actCount = Number(res.alerts.summary.active_count ?? res.alerts.active_alerts.length)
      pushToast(
        actCount > 0 ? 'info' : 'success',
        `滚动推演完成（${res.elapsed_seconds.toFixed(2)}s），触发活动预警 ${actCount} 条`,
      )
    },
    onError: (err) => {
      pushToast('error', err instanceof Error ? err.message : '滚动推演失败')
    },
  })

  const cmMutation = useMutation({
    mutationFn: (vars: { alertType?: string | null; alertIndex?: number }) =>
      apiClient.evaluateTwinCountermeasures({
        project_id: project!.project_id,
        scenario_id: effectiveScenarioId,
        snapshot: buildSnapshotPayload(),
        alert_type: vars.alertType ?? null,
        alert_index: vars.alertIndex ?? 0,
        max_iters: maxIters,
        seed: 42,
      }),
    onSuccess: (res) => {
      setTradeoffRes(res)
      pushToast(
        'success',
        `已生成 ${res.tradeoff_report.outcomes.length} 套应急对策量化对比`,
      )
    },
    onError: (err) => {
      pushToast('error', err instanceof Error ? err.message : '对策推演失败')
    },
  })

  const handleResetBaseline = () => {
    setInvRows([])
    setInTransitRows([])
    setWipRows([])
    setEventRows([])
    setPrevAlerts([])
    setPeriodCounter(1)
    setSnapshotId('SNAP_BASE_W01')
    setTradeoffRes(null)
    pushToast('info', '已重置为空快照（使用场景常规初态）')
  }

  const handleLoadDrillPreset = () => {
    const firstDc = String(dcSites[0]?.site_id ?? sites[0]?.site_id ?? '')
    const firstFac = String(factorySites[0]?.site_id ?? sites[0]?.site_id ?? '')
    const firstFinSku = finishedSkuIds[0] ?? String(products[0]?.sku_id ?? '')
    const firstRawSku = rawSkuIds[0] ?? String(products[0]?.sku_id ?? '')
    const firstSup = String(
      suppliers.find((s) => String(s.supply_role) === 'PRIMARY')?.supplier_id ??
        suppliers[0]?.supplier_id ??
        sites.find((s) => String(s.site_type) === 'SUPPLIER')?.site_id ??
        '',
    )
    const firstLine = String(
      lines.find((l) => String(l.factory_id) === firstFac)?.line_id ?? lines[0]?.line_id ?? '',
    )

    if (!firstDc || !firstFinSku) {
      pushToast('error', '当前场景主数据尚未就绪，请稍候再试')
      return
    }

    const dcPol = invPolicies.find(
      (p) => String(p.site_id) === firstDc && String(p.sku_id) === firstFinSku,
    )
    const facPol = invPolicies.find(
      (p) => String(p.site_id) === firstFac && String(p.sku_id) === firstRawSku,
    )
    const dcSs = asNum(dcPol?.safety_stock_s, 200)
    const facSs = asNum(facPol?.safety_stock_s, 400)

    const nextInv: InventorySnapshotRecord[] = [
      {
        site_id: firstDc,
        sku_id: firstFinSku,
        on_hand_qty: Math.max(1, Math.round(dcSs * 0.2)),
        reserved_qty: 0,
      },
    ]
    if (firstFac && firstRawSku) {
      nextInv.push({
        site_id: firstFac,
        sku_id: firstRawSku,
        on_hand_qty: Math.max(1, Math.round(facSs * 0.3)),
        reserved_qty: 0,
      })
    }

    const nextTransit: InTransitShipmentRecord[] = firstFac
      ? [
          {
            shipment_id: 'TR_UI_001',
            origin_site_id: firstFac,
            dest_site_id: firstDc,
            sku_id: firstFinSku,
            qty: 120,
            eta_at: `${addDaysIsoDate(effectiveAsOfDate, 3)}T14:00:00`,
          },
        ]
      : []

    const nextWip: WipOrderRecord[] = firstFac
      ? [
          {
            wo_id: 'WIP_UI_001',
            factory_id: firstFac,
            sku_id: firstFinSku,
            remaining_qty: 90,
            completed_qty: 30,
            expected_finish_at: `${addDaysIsoDate(effectiveAsOfDate, 2)}T18:00:00`,
            line_id: firstLine || null,
          },
        ]
      : []

    const nextEvents: Array<Record<string, unknown>> = firstSup
      ? [
          {
            event_type: 'FACILITY_CLOSE',
            target_id: firstSup,
            start_at: `${effectiveAsOfDate}T00:00:00`,
            duration_days: 10,
            param_1: 1.0,
            param_2: '演练：主供应源计划外停工 10 天',
          },
        ]
      : []

    setInvRows(nextInv)
    setInTransitRows(nextTransit)
    setWipRows(nextWip)
    setEventRows(nextEvents)
    setPrevAlerts([])
    setPeriodCounter(1)
    setSnapshotId('SNAP_DRILL_W01')
    setTradeoffRes(null)
    pushToast('success', `已基于主数据填充演练快照（目标 DC: ${firstDc} / 供应商: ${firstSup || '无'}）`)
  }

  const handleAdvancePeriod = () => {
    if (!forecastRes) return
    const nextIdx = periodCounter + 1
    const nextDate = addDaysIsoDate(effectiveAsOfDate, 7)
    const nextId = `SNAP_ROLL_W${String(nextIdx).padStart(2, '0')}`
    const carriedAlerts = forecastRes.alerts.active_alerts
    // 新一期推进时模拟在途到货、清除一次性已处置突发事件，检验 RESOLVED/PERSISTING 转变
    setPrevAlerts(carriedAlerts)
    setPeriodCounter(nextIdx)
    setAsOfDate(nextDate)
    setSnapshotId(nextId)
    forecastMutation.mutate({
      snapshot: buildSnapshotPayload(nextId, nextDate),
      previousAlerts: carriedAlerts,
    })
  }

  const handleImportJson = async (file: File) => {
    try {
      const txt = await file.text()
      const parsed = JSON.parse(txt) as Partial<OperationalSnapshot>
      if (parsed.snapshot_id) setSnapshotId(parsed.snapshot_id)
      if (parsed.as_of) setAsOfDate(String(parsed.as_of).slice(0, 10))
      if (typeof parsed.horizon_weeks === 'number') setHorizonWeeks(parsed.horizon_weeks)
      setInvRows(Array.isArray(parsed.inventory) ? parsed.inventory : [])
      setInTransitRows(Array.isArray(parsed.in_transit) ? parsed.in_transit : [])
      setWipRows(Array.isArray(parsed.wip_orders) ? parsed.wip_orders : [])
      setEventRows(Array.isArray(parsed.active_events) ? parsed.active_events : [])
      pushToast('success', `已载入快照 JSON：${parsed.snapshot_id ?? file.name}`)
    } catch (err) {
      pushToast('error', err instanceof Error ? err.message : '快照 JSON 解析失败')
    }
  }

  // 图表 1：库存安全覆盖率（最低前 12 条）
  const invCovOption = useMemo<EChartsOption>(() => {
    const rows = [...(forecastRes?.projected_inventory ?? [])]
      .sort((a, b) => a.ss_coverage_ratio - b.ss_coverage_ratio)
      .slice(0, 12)
    const labels = rows.map((r) => `${r.site_id} · ${r.sku_id}`)
    const values = rows.map((r) => ({
      value: Number((r.ss_coverage_ratio * 100).toFixed(1)),
      itemStyle: {
        color:
          r.ss_coverage_ratio < 0.5
            ? '#dc2626'
            : r.ss_coverage_ratio < 1.0
              ? '#d97706'
              : '#059669',
      },
    }))
    return {
      tooltip: { trigger: 'axis', axisPointer: { type: 'shadow' } },
      grid: { left: 160, right: 26, top: 28, bottom: 28 },
      xAxis: {
        type: 'value',
        name: '覆盖率 %',
        splitLine: { lineStyle: { color: gridColor } },
        axisLabel: { color: textColor, fontSize: 10 },
      },
      yAxis: {
        type: 'category',
        inverse: true,
        data: labels,
        axisLabel: { color: textColor, fontSize: 10, interval: 0 },
      },
      series: [
        {
          name: '期末库存/安全库存',
          type: 'bar',
          data: values,
          markLine: {
            symbol: 'none',
            label: { fontSize: 10 },
            lineStyle: { type: 'dashed', color: '#d97706' },
            data: [{ xAxis: 100, name: '安全库存线' }],
          },
        },
      ],
    }
  }, [forecastRes, gridColor, textColor])

  // 图表 2：产线分周负荷构成
  const lineLoadOption = useMemo<EChartsOption>(() => {
    const rows = (forecastRes?.line_load ?? []).slice(0, 16)
    const labels = rows.map((r) => `${r.line_id} · ${r.period_id}`)
    return {
      tooltip: { trigger: 'axis', axisPointer: { type: 'shadow' } },
      legend: { top: 0, textStyle: { fontSize: 11, color: textColor } },
      grid: { left: 145, right: 20, top: 34, bottom: 28 },
      xAxis: {
        type: 'value',
        name: '小时 (h)',
        splitLine: { lineStyle: { color: gridColor } },
        axisLabel: { color: textColor, fontSize: 10 },
      },
      yAxis: {
        type: 'category',
        inverse: true,
        data: labels,
        axisLabel: { color: textColor, fontSize: 10, interval: 0 },
      },
      series: [
        {
          name: '计划加工',
          type: 'bar',
          stack: 'h',
          itemStyle: { color: '#2563eb' },
          data: rows.map((r) => Number(r.processing_hours.toFixed(1))),
        },
        {
          name: 'WIP 在制',
          type: 'bar',
          stack: 'h',
          itemStyle: { color: '#4f46e5' },
          data: rows.map((r) => Number(r.wip_load_hours.toFixed(1))),
        },
        {
          name: '换型损耗',
          type: 'bar',
          stack: 'h',
          itemStyle: { color: '#d97706' },
          data: rows.map((r) => Number(r.changeover_loss_hours.toFixed(1))),
        },
        {
          name: '停机损耗',
          type: 'bar',
          stack: 'h',
          itemStyle: { color: '#94a3b8' },
          data: rows.map((r) => Number(r.downtime_loss_hours.toFixed(1))),
        },
      ],
    }
  }, [forecastRes, gridColor, textColor])

  // 图表 3：应急对策追加成本 vs 净收益对比
  const tradeoffChartOption = useMemo<EChartsOption>(() => {
    const outcomes = tradeoffRes?.tradeoff_report.outcomes ?? []
    return {
      tooltip: { trigger: 'axis', axisPointer: { type: 'shadow' } },
      legend: { top: 2, textStyle: { fontSize: 11, color: textColor } },
      grid: { left: 72, right: 20, top: 54, bottom: 52 },
      xAxis: {
        type: 'category',
        data: outcomes.map((o) => o.name),
        axisLabel: { color: textColor, fontSize: 10, interval: 0, rotate: 12 },
      },
      yAxis: {
        type: 'value',
        name: 'CNY',
        nameGap: 14,
        splitLine: { lineStyle: { color: gridColor } },
        axisLabel: { color: textColor, fontSize: 10 },
      },
      series: [
        {
          name: '追加执行成本',
          type: 'bar',
          itemStyle: { color: '#d97706' },
          data: outcomes.map((o) => Math.round(o.incremental_action_cost_cny)),
        },
        {
          name: '挽回缺货价值',
          type: 'bar',
          itemStyle: { color: '#2563eb' },
          data: outcomes.map((o) => Math.round(o.recovered_value_cny)),
        },
        {
          name: '净收益 (CNY)',
          type: 'bar',
          itemStyle: { color: '#059669' },
          data: outcomes.map((o) => Math.round(o.net_benefit_cny)),
        },
      ],
    }
  }, [tradeoffRes, gridColor, textColor])

  const displayedInvRows = useMemo(() => {
    const all = forecastRes?.projected_inventory ?? []
    return onlyBreachRows ? all.filter((r) => r.ss_coverage_ratio < 1.0) : all
  }, [forecastRes, onlyBreachRows])

  if (!project) {
    return (
      <div className="surface-card flex h-64 items-center justify-center text-sm text-[var(--text-muted)]">
        请先同步或选择一个工程以启用运营数字孪生推演
      </div>
    )
  }

  const activeAlerts = forecastRes?.alerts.active_alerts ?? []
  const resolvedAlerts = forecastRes?.alerts.resolved_alerts ?? []
  const alertSummary = forecastRes?.alerts.summary ?? {}
  const lifecycleCounts = (alertSummary.by_lifecycle as Record<string, number> | undefined) ?? {}
  const recommendedId = tradeoffRes?.tradeoff_report.recommended_action_id
  const recommendedOutcome: CountermeasureOutcome | undefined =
    tradeoffRes?.tradeoff_report.outcomes.find((o) => o.action_id === recommendedId)

  return (
    <div className="space-y-4">
      {/* 1. 顶部控制与快照配置栏 */}
      <section className="surface-card p-4">
        <div className="flex flex-wrap items-center justify-between gap-3 border-b border-[var(--border-subtle)] pb-3">
          <div className="flex items-center gap-2">
            <Radar className="h-4 w-4 text-[var(--accent-primary)]" />
            <div>
              <h2 className="text-sm font-semibold">运营级数字孪生工作台</h2>
              <p className="text-[11px] text-[var(--text-muted)]">
                时点快照覆写 · 分级预警生命周期追踪 · 应急对策量化权衡
              </p>
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              onClick={handleResetBaseline}
              className="inline-flex h-8 items-center gap-1 rounded-md border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-2.5 text-xs text-[var(--text-secondary)] hover:bg-[var(--bg-surface-muted)]"
            >
              常规基态
            </button>
            <button
              type="button"
              onClick={handleLoadDrillPreset}
              className="inline-flex h-8 items-center gap-1.5 rounded-md border border-[var(--accent-primary)] bg-[var(--accent-primary-soft)] px-2.5 text-xs font-medium text-[var(--accent-primary)] hover:opacity-90"
            >
              <Sparkles className="h-3.5 w-3.5" />
              一键构建低库存+断供演练
            </button>
            <input
              ref={fileInputRef}
              type="file"
              accept=".json"
              className="hidden"
              onChange={(e) => {
                const f = e.target.files?.[0]
                if (f) void handleImportJson(f)
                e.target.value = ''
              }}
            />
            <button
              type="button"
              onClick={() => fileInputRef.current?.click()}
              className="inline-flex h-8 items-center gap-1 rounded-md border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-2.5 text-xs text-[var(--text-secondary)] hover:bg-[var(--bg-surface-muted)]"
            >
              <Upload className="h-3.5 w-3.5" />
              导入快照 JSON
            </button>
          </div>
        </div>

        {/* 核心参数输入网格 */}
        <div className="mt-3 grid grid-cols-2 gap-3 md:grid-cols-6">
          <div>
            <label className="mb-1 block text-[11px] text-[var(--text-muted)]">推演场景</label>
            <select
              value={effectiveScenarioId}
              onChange={(e) => setScenarioId(e.target.value)}
              className="h-8 w-full rounded-md border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-2 text-xs outline-none focus:border-[var(--accent-primary)]"
            >
              {scenarios.map((s) => (
                <option key={s.scenario_id} value={s.scenario_id}>
                  {s.scenario_id}
                </option>
              ))}
            </select>
          </div>

          <div>
            <label className="mb-1 block text-[11px] text-[var(--text-muted)]">快照 ID</label>
            <input
              type="text"
              value={snapshotId}
              onChange={(e) => setSnapshotId(e.target.value)}
              className="mono h-8 w-full rounded-md border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-2 text-xs outline-none focus:border-[var(--accent-primary)]"
            />
          </div>

          <div>
            <label className="mb-1 block text-[11px] text-[var(--text-muted)]">时点基准 (as_of)</label>
            <input
              type="date"
              value={effectiveAsOfDate}
              onChange={(e) => setAsOfDate(e.target.value)}
              className="num h-8 w-full rounded-md border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-2 text-xs outline-none focus:border-[var(--accent-primary)]"
            />
          </div>

          <div>
            <label className="mb-1 block text-[11px] text-[var(--text-muted)]">滚动视窗 (周)</label>
            <input
              type="number"
              min={1}
              max={12}
              value={horizonWeeks}
              onChange={(e) => setHorizonWeeks(Math.max(1, Math.min(12, Number(e.target.value) || 4)))}
              className="num h-8 w-full rounded-md border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-2 text-xs outline-none focus:border-[var(--accent-primary)]"
            />
          </div>

          <div>
            <label className="mb-1 block text-[11px] text-[var(--text-muted)]">快循环轮次</label>
            <input
              type="number"
              min={1}
              max={6}
              value={maxIters}
              onChange={(e) => setMaxIters(Math.max(1, Math.min(6, Number(e.target.value) || 2)))}
              className="num h-8 w-full rounded-md border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-2 text-xs outline-none focus:border-[var(--accent-primary)]"
            />
          </div>

          <div className="flex items-end pb-1">
            <label className="inline-flex cursor-pointer items-center gap-1.5 text-xs text-[var(--text-secondary)]">
              <input
                type="checkbox"
                checked={persistRun}
                onChange={(e) => setPersistRun(e.target.checked)}
                className="rounded border-[var(--border-subtle)]"
              />
              <span>落库至工程对比篮</span>
            </label>
          </div>
        </div>

        {/* 快照明细编辑子 Tab */}
        <div className="mt-4 flex flex-wrap items-center justify-between gap-2 border-b border-[var(--border-subtle)] pb-2">
          <div className="flex flex-wrap gap-1.5">
            {(
              [
                { id: 'inventory', label: `站点库存覆写 (${invRows.length})` },
                { id: 'in_transit', label: `在途运单 ETA (${inTransitRows.length})` },
                { id: 'wip_orders', label: `车间在制 WIP (${wipRows.length})` },
                { id: 'events', label: `活动风险事件 (${eventRows.length})` },
              ] as Array<{ id: SnapshotTab; label: string }>
            ).map((t) => (
              <button
                key={t.id}
                type="button"
                onClick={() => setSnapshotTab(t.id)}
                className={`rounded-md px-2.5 py-1 text-xs font-medium transition-colors ${
                  snapshotTab === t.id
                    ? 'bg-[var(--accent-primary-soft)] text-[var(--accent-primary)]'
                    : 'text-[var(--text-secondary)] hover:bg-[var(--bg-surface-muted)]'
                }`}
              >
                {t.label}
              </button>
            ))}
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              disabled={!effectiveScenarioId || forecastMutation.isPending}
              onClick={() =>
                forecastMutation.mutate({
                  snapshot: buildSnapshotPayload(),
                  previousAlerts: prevAlerts,
                })
              }
              className="inline-flex h-8 items-center gap-1.5 rounded-md bg-[var(--accent-primary)] px-3.5 text-xs font-medium text-white hover:bg-[var(--accent-primary-hover)] disabled:opacity-50"
            >
              <Activity className="h-3.5 w-3.5" />
              {forecastMutation.isPending ? '推演计算中...' : '运行滚动推演'}
            </button>

            <button
              type="button"
              disabled={!forecastRes || forecastMutation.isPending}
              onClick={handleAdvancePeriod}
              title="将当前活动预警传给下一期（+7天），检验 NEW -> PERSISTING / ESCALATED / RESOLVED 变化"
              className="inline-flex h-8 items-center gap-1 rounded-md border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-3 text-xs font-medium text-[var(--text-secondary)] hover:bg-[var(--bg-surface-muted)] disabled:opacity-45"
            >
              <FastForward className="h-3.5 w-3.5" />
              推进至下一期 (+7天)
            </button>
          </div>
        </div>

        {/* 4 个快照数据表格 */}
        <div className="mt-3">
          {snapshotTab === 'inventory' && (
            <div className="space-y-2">
              <div className="flex justify-end">
                <button
                  type="button"
                  onClick={() =>
                    setInvRows((prev) => [
                      ...prev,
                      {
                        site_id: String(dcSites[0]?.site_id ?? sites[0]?.site_id ?? ''),
                        sku_id: finishedSkuIds[0] ?? String(products[0]?.sku_id ?? ''),
                        on_hand_qty: 50,
                        reserved_qty: 0,
                      },
                    ])
                  }
                  className="inline-flex items-center gap-1 text-xs font-medium text-[var(--accent-primary)] hover:underline"
                >
                  <Plus className="h-3.5 w-3.5" /> 新增库存覆写行
                </button>
              </div>
              {invRows.length === 0 ? (
                <div className="rounded-md bg-[var(--bg-surface-muted)] px-3 py-2.5 text-xs text-[var(--text-muted)]">
                  未添加库存覆写（推演将直接使用场景默认期初库存）。可点击右上角“一键构建低库存+断供演练”或手动新增行。
                </div>
              ) : (
                <div className="overflow-x-auto">
                  <table className="w-full text-left text-xs">
                    <thead>
                      <tr className="border-b border-[var(--border-subtle)] text-[var(--text-muted)]">
                        <th className="py-1.5 pr-2">站点 (site_id)</th>
                        <th className="py-1.5 pr-2">物料 (sku_id)</th>
                        <th className="py-1.5 pr-2 text-right">现存量 (on_hand)</th>
                        <th className="py-1.5 pr-2 text-right">已预留 (reserved)</th>
                        <th className="py-1.5 text-right">操作</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-[var(--border-subtle)]">
                      {invRows.map((row, idx) => (
                        <tr key={idx}>
                          <td className="py-1.5 pr-2">
                            <select
                              value={row.site_id}
                              onChange={(e) =>
                                setInvRows((p) =>
                                  p.map((x, i) => (i === idx ? { ...x, site_id: e.target.value } : x)),
                                )
                              }
                              className="h-7 rounded border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-1.5 text-xs"
                            >
                              {sites.map((s) => (
                                <option key={String(s.site_id)} value={String(s.site_id)}>
                                  {String(s.site_id)} ({String(s.site_type)})
                                </option>
                              ))}
                            </select>
                          </td>
                          <td className="py-1.5 pr-2">
                            <select
                              value={row.sku_id}
                              onChange={(e) =>
                                setInvRows((p) =>
                                  p.map((x, i) => (i === idx ? { ...x, sku_id: e.target.value } : x)),
                                )
                              }
                              className="h-7 rounded border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-1.5 text-xs"
                            >
                              {products.map((pr) => (
                                <option key={String(pr.sku_id)} value={String(pr.sku_id)}>
                                  {String(pr.sku_id)}
                                </option>
                              ))}
                            </select>
                          </td>
                          <td className="py-1.5 pr-2 text-right">
                            <input
                              type="number"
                              min={0}
                              value={row.on_hand_qty}
                              onChange={(e) =>
                                setInvRows((p) =>
                                  p.map((x, i) =>
                                    i === idx ? { ...x, on_hand_qty: Math.max(0, Number(e.target.value) || 0) } : x,
                                  ),
                                )
                              }
                              className="num h-7 w-24 rounded border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-1.5 text-right text-xs"
                            />
                          </td>
                          <td className="py-1.5 pr-2 text-right">
                            <input
                              type="number"
                              min={0}
                              value={row.reserved_qty ?? 0}
                              onChange={(e) =>
                                setInvRows((p) =>
                                  p.map((x, i) =>
                                    i === idx ? { ...x, reserved_qty: Math.max(0, Number(e.target.value) || 0) } : x,
                                  ),
                                )
                              }
                              className="num h-7 w-24 rounded border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-1.5 text-right text-xs"
                            />
                          </td>
                          <td className="py-1.5 text-right">
                            <button
                              type="button"
                              onClick={() => setInvRows((p) => p.filter((_, i) => i !== idx))}
                              className="text-[var(--text-muted)] hover:text-[var(--danger)]"
                            >
                              <Trash2 className="h-3.5 w-3.5" />
                            </button>
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </div>
          )}

          {snapshotTab === 'in_transit' && (
            <div className="space-y-2">
              <div className="flex justify-end">
                <button
                  type="button"
                  onClick={() =>
                    setInTransitRows((prev) => [
                      ...prev,
                      {
                        shipment_id: `TR_UI_${prev.length + 1}`,
                        origin_site_id: String(factorySites[0]?.site_id ?? sites[0]?.site_id ?? ''),
                        dest_site_id: String(dcSites[0]?.site_id ?? sites[0]?.site_id ?? ''),
                        sku_id: finishedSkuIds[0] ?? String(products[0]?.sku_id ?? ''),
                        qty: 100,
                        eta_at: `${addDaysIsoDate(effectiveAsOfDate, 3)}T12:00:00`,
                      },
                    ])
                  }
                  className="inline-flex items-center gap-1 text-xs font-medium text-[var(--accent-primary)] hover:underline"
                >
                  <Plus className="h-3.5 w-3.5" /> 新增在途运单
                </button>
              </div>
              {inTransitRows.length === 0 ? (
                <div className="rounded-md bg-[var(--bg-surface-muted)] px-3 py-2.5 text-xs text-[var(--text-muted)]">
                  当前无额外在途调拨/采购运单。
                </div>
              ) : (
                <div className="overflow-x-auto">
                  <table className="w-full text-left text-xs">
                    <thead>
                      <tr className="border-b border-[var(--border-subtle)] text-[var(--text-muted)]">
                        <th className="py-1.5 pr-2">运单号</th>
                        <th className="py-1.5 pr-2">起点 → 终点</th>
                        <th className="py-1.5 pr-2">物料</th>
                        <th className="py-1.5 pr-2 text-right">数量</th>
                        <th className="py-1.5 pr-2">预计到达 (ETA)</th>
                        <th className="py-1.5 text-right">操作</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-[var(--border-subtle)]">
                      {inTransitRows.map((row, idx) => (
                        <tr key={idx}>
                          <td className="mono py-1.5 pr-2">{row.shipment_id}</td>
                          <td className="py-1.5 pr-2">
                            {row.origin_site_id} → {row.dest_site_id}
                          </td>
                          <td className="mono py-1.5 pr-2">{row.sku_id}</td>
                          <td className="num py-1.5 pr-2 text-right">{row.qty}</td>
                          <td className="mono py-1.5 pr-2">{row.eta_at}</td>
                          <td className="py-1.5 text-right">
                            <button
                              type="button"
                              onClick={() => setInTransitRows((p) => p.filter((_, i) => i !== idx))}
                              className="text-[var(--text-muted)] hover:text-[var(--danger)]"
                            >
                              <Trash2 className="h-3.5 w-3.5" />
                            </button>
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </div>
          )}

          {snapshotTab === 'wip_orders' && (
            <div className="space-y-2">
              <div className="flex justify-end">
                <button
                  type="button"
                  onClick={() =>
                    setWipRows((prev) => [
                      ...prev,
                      {
                        wo_id: `WIP_UI_${prev.length + 1}`,
                        factory_id: String(factorySites[0]?.site_id ?? sites[0]?.site_id ?? ''),
                        sku_id: finishedSkuIds[0] ?? String(products[0]?.sku_id ?? ''),
                        remaining_qty: 80,
                        completed_qty: 20,
                        expected_finish_at: `${addDaysIsoDate(effectiveAsOfDate, 2)}T16:00:00`,
                        line_id: String(lines[0]?.line_id ?? '') || null,
                      },
                    ])
                  }
                  className="inline-flex items-center gap-1 text-xs font-medium text-[var(--accent-primary)] hover:underline"
                >
                  <Plus className="h-3.5 w-3.5" /> 新增 WIP 在制工单
                </button>
              </div>
              {wipRows.length === 0 ? (
                <div className="rounded-md bg-[var(--bg-surface-muted)] px-3 py-2.5 text-xs text-[var(--text-muted)]">
                  当前无额外车间在制 WIP 工单。
                </div>
              ) : (
                <div className="overflow-x-auto">
                  <table className="w-full text-left text-xs">
                    <thead>
                      <tr className="border-b border-[var(--border-subtle)] text-[var(--text-muted)]">
                        <th className="py-1.5 pr-2">工单号</th>
                        <th className="py-1.5 pr-2">工厂 / 产线</th>
                        <th className="py-1.5 pr-2">SKU</th>
                        <th className="py-1.5 pr-2 text-right">剩余量</th>
                        <th className="py-1.5 pr-2">预计完工</th>
                        <th className="py-1.5 text-right">操作</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-[var(--border-subtle)]">
                      {wipRows.map((row, idx) => (
                        <tr key={idx}>
                          <td className="mono py-1.5 pr-2">{row.wo_id}</td>
                          <td className="py-1.5 pr-2">
                            {row.factory_id} {row.line_id ? `· ${row.line_id}` : ''}
                          </td>
                          <td className="mono py-1.5 pr-2">{row.sku_id}</td>
                          <td className="num py-1.5 pr-2 text-right">{row.remaining_qty}</td>
                          <td className="mono py-1.5 pr-2">{row.expected_finish_at}</td>
                          <td className="py-1.5 text-right">
                            <button
                              type="button"
                              onClick={() => setWipRows((p) => p.filter((_, i) => i !== idx))}
                              className="text-[var(--text-muted)] hover:text-[var(--danger)]"
                            >
                              <Trash2 className="h-3.5 w-3.5" />
                            </button>
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </div>
          )}

          {snapshotTab === 'events' && (
            <div className="space-y-2">
              <div className="flex justify-end">
                <button
                  type="button"
                  onClick={() => {
                    const targetSup = String(
                      suppliers[0]?.supplier_id ??
                        sites.find((s) => String(s.site_type) === 'SUPPLIER')?.site_id ??
                        sites[0]?.site_id ??
                        '',
                    )
                    setEventRows((prev) => [
                      ...prev,
                      {
                        event_type: 'FACILITY_CLOSE',
                        target_id: targetSup,
                        start_at: `${effectiveAsOfDate}T00:00:00`,
                        duration_days: 7,
                        param_1: 1.0,
                        param_2: '手动新增断供事件',
                      },
                    ])
                  }}
                  className="inline-flex items-center gap-1 text-xs font-medium text-[var(--accent-primary)] hover:underline"
                >
                  <Plus className="h-3.5 w-3.5" /> 新增中断事件
                </button>
              </div>
              {eventRows.length === 0 ? (
                <div className="rounded-md bg-[var(--bg-surface-muted)] px-3 py-2.5 text-xs text-[var(--text-muted)]">
                  当前无额外叠加风险事件（仅保留基准场景自带事件）。
                </div>
              ) : (
                <div className="overflow-x-auto">
                  <table className="w-full text-left text-xs">
                    <thead>
                      <tr className="border-b border-[var(--border-subtle)] text-[var(--text-muted)]">
                        <th className="py-1.5 pr-2">事件类型</th>
                        <th className="py-1.5 pr-2">目标对象</th>
                        <th className="py-1.5 pr-2">开始时间</th>
                        <th className="py-1.5 pr-2 text-right">持续天数</th>
                        <th className="py-1.5 pr-2">说明</th>
                        <th className="py-1.5 text-right">操作</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-[var(--border-subtle)]">
                      {eventRows.map((ev, idx) => (
                        <tr key={idx}>
                          <td className="mono py-1.5 pr-2">{String(ev.event_type ?? '')}</td>
                          <td className="mono py-1.5 pr-2">{String(ev.target_id ?? '')}</td>
                          <td className="mono py-1.5 pr-2">{String(ev.start_at ?? '')}</td>
                          <td className="num py-1.5 pr-2 text-right">{String(ev.duration_days ?? '')}</td>
                          <td className="py-1.5 pr-2 text-[var(--text-muted)]">{String(ev.param_2 ?? '')}</td>
                          <td className="py-1.5 text-right">
                            <button
                              type="button"
                              onClick={() => setEventRows((p) => p.filter((_, i) => i !== idx))}
                              className="text-[var(--text-muted)] hover:text-[var(--danger)]"
                            >
                              <Trash2 className="h-3.5 w-3.5" />
                            </button>
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </div>
          )}
        </div>
      </section>

      {/* 2. 推演结果区 */}
      {!forecastRes ? (
        <div className="surface-card flex flex-col items-center justify-center gap-2 py-12 text-center">
          <Radar className="h-8 w-8 text-[var(--text-muted)]" />
          <div className="text-sm font-medium text-[var(--text-secondary)]">
            请构建实态快照后点击「运行滚动推演」
          </div>
          <p className="max-w-lg text-xs text-[var(--text-muted)]">
            支持实时注入站点库存、在途 ETA、车间 WIP 与断供事件，在数秒内完成滚动网络重算、分级预警与应急对策 ROI 对比。
          </p>
        </div>
      ) : (
        <>
          {/* 2.1 KPI 摘要卡 */}
          <section className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-4">
            <KpiCard
              label="滚动窗口 OTIF"
              value={asNum(forecastRes.summary.otif_ratio, 1)}
              formatMode="percent"
              better="higher"
              subtitle={`缺货订单：${asNum(forecastRes.summary.stockout_orders_count, 0)} 笔`}
            />
            <KpiCard
              label="滚动预计网络总成本"
              value={asNum(forecastRes.summary.total_cost_cny, 0)}
              unit="CNY"
              better="lower"
              subtitle={`快照耗时 ${forecastRes.elapsed_seconds.toFixed(2)}s · Run: ${forecastRes.run_id}`}
            />
            <KpiCard
              label="当前活动预警数"
              value={asNum(alertSummary.active_count, activeAlerts.length)}
              unit="条"
              better="lower"
              subtitle={`危急 ${asNum(alertSummary.critical_count)} · 预警 ${asNum(alertSummary.warning_count)} · 新增 ${asNum(lifecycleCounts.NEW)} / 持续 ${asNum(lifecycleCounts.PERSISTING)} / 已消 ${asNum(alertSummary.resolved_count)}`}
            />
            <KpiCard
              label="预估财务风险敞口"
              value={asNum(alertSummary.total_estimated_financial_impact_cny, 0)}
              unit="CNY"
              better="lower"
              subtitle={`平均产线有效产能 ${(asNum(forecastRes.summary.avg_effective_cap_ratio, 1) * 100).toFixed(1)}%`}
            />
          </section>

          {/* 2.2 中段双栏：分级预警列表 + 库存/负荷图表 */}
          <section className="grid grid-cols-1 gap-4 lg:grid-cols-12">
            {/* 左栏：分级预警与生命周期清单 */}
            <div className="surface-card flex flex-col p-4 lg:col-span-6">
              <div className="mb-3 flex items-center justify-between gap-2">
                <div className="flex items-center gap-2">
                  <ShieldAlert className="h-4 w-4 text-[var(--warning)]" />
                  <h3 className="text-sm font-semibold">分级预警清单</h3>
                </div>
                <button
                  type="button"
                  disabled={cmMutation.isPending}
                  onClick={() => cmMutation.mutate({ alertType: null, alertIndex: 0 })}
                  className="inline-flex h-7 items-center gap-1 rounded-md border border-[var(--accent-primary)] bg-[var(--accent-primary-soft)] px-2.5 text-xs font-medium text-[var(--accent-primary)] hover:opacity-90 disabled:opacity-50"
                >
                  <Flame className="h-3.5 w-3.5" />
                  {cmMutation.isPending ? '推演对策中...' : '针对最高危预警推演对策'}
                </button>
              </div>

              {activeAlerts.length === 0 ? (
                <div className="flex flex-1 flex-col items-center justify-center gap-1.5 rounded-lg bg-[var(--bg-surface-muted)] p-6 text-center">
                  <CheckCircle2 className="h-6 w-6 text-[var(--positive)]" />
                  <div className="text-xs font-medium text-[var(--text-primary)]">
                    当前滚动窗口内未触发红黄线预警
                  </div>
                  <div className="text-[11px] text-[var(--text-muted)]">
                    仍可点击右上角按钮对网络进行常规韧性预案对比推演
                  </div>
                </div>
              ) : (
                <div className="max-h-[400px] space-y-2.5 overflow-y-auto pr-1">
                  {activeAlerts.map((a, idx) => (
                    <div
                      key={a.alert_id}
                      className="rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-surface-muted)] p-3 transition-colors hover:border-[var(--border-strong)]"
                    >
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <div className="flex flex-wrap items-center gap-1.5">
                          <span
                            className={`rounded px-1.5 py-0.5 text-[10px] font-semibold ${SEVERITY_BADGE[a.severity]}`}
                          >
                            {a.severity}
                          </span>
                          <span
                            className={`rounded px-1.5 py-0.5 text-[10px] font-medium ${LIFECYCLE_BADGE[a.lifecycle_status]}`}
                          >
                            {a.lifecycle_status}
                          </span>
                          <span className="text-xs font-semibold text-[var(--text-primary)]">
                            {ALERT_TYPE_LABELS[a.alert_type] ?? a.alert_type}
                          </span>
                          <span className="mono text-[11px] text-[var(--text-muted)]">
                            {a.entity_id}
                            {a.sku_id ? ` · ${a.sku_id}` : ''}
                          </span>
                        </div>

                        <span className="num text-xs font-semibold text-[var(--danger)]">
                          风险 ¥{Math.round(a.estimated_financial_impact_cny).toLocaleString('zh-CN')}
                        </span>
                      </div>

                      <p className="mt-1.5 text-xs text-[var(--text-secondary)]">{a.summary_zh}</p>

                      <div className="mt-2 flex flex-wrap items-center justify-between gap-2">
                        <span className="num text-[11px] text-[var(--text-muted)]">
                          指标 {a.metric_name}: {a.observed_value} (阈值 {a.threshold_value})
                        </span>
                        <button
                          type="button"
                          disabled={cmMutation.isPending}
                          onClick={() =>
                            cmMutation.mutate({ alertType: a.alert_type, alertIndex: idx })
                          }
                          className="inline-flex items-center gap-1 rounded border border-[var(--border-strong)] bg-[var(--bg-surface)] px-2 py-0.5 text-[11px] font-medium text-[var(--accent-primary)] hover:bg-[var(--accent-primary-soft)] disabled:opacity-50"
                        >
                          推演应急对策 <ArrowRight className="h-3 w-3" />
                        </button>
                      </div>
                    </div>
                  ))}
                </div>
              )}

              {resolvedAlerts.length > 0 && (
                <div className="mt-3 border-t border-[var(--border-subtle)] pt-2.5">
                  <div className="mb-1.5 text-[11px] font-medium text-[var(--positive)]">
                    本期已消除预警 ({resolvedAlerts.length} 条)
                  </div>
                  <div className="space-y-1">
                    {resolvedAlerts.map((ra) => (
                      <div
                        key={ra.alert_id}
                        className="flex items-center justify-between rounded bg-[var(--positive-soft)] px-2.5 py-1 text-[11px] text-[var(--positive)]"
                      >
                        <span>{ra.summary_zh}</span>
                        <span className="mono">{ra.lifecycle_status}</span>
                      </div>
                    ))}
                  </div>
                </div>
              )}
            </div>

            {/* 右栏：库存覆盖率 & 产线负荷图表 */}
            <div className="surface-card flex flex-col p-4 lg:col-span-6">
              <div className="mb-2 flex items-center justify-between gap-2">
                <h3 className="text-sm font-semibold">滚动投影视图</h3>
                <div className="flex gap-1">
                  <button
                    type="button"
                    onClick={() => setChartTab('inventory_cov')}
                    className={`rounded px-2.5 py-1 text-xs font-medium ${
                      chartTab === 'inventory_cov'
                        ? 'bg-[var(--accent-primary-soft)] text-[var(--accent-primary)]'
                        : 'text-[var(--text-secondary)] hover:bg-[var(--bg-surface-muted)]'
                    }`}
                  >
                    库存安全覆盖率
                  </button>
                  <button
                    type="button"
                    onClick={() => setChartTab('line_load')}
                    className={`rounded px-2.5 py-1 text-xs font-medium ${
                      chartTab === 'line_load'
                        ? 'bg-[var(--accent-primary-soft)] text-[var(--accent-primary)]'
                        : 'text-[var(--text-secondary)] hover:bg-[var(--bg-surface-muted)]'
                    }`}
                  >
                    产线分周负荷
                  </button>
                </div>
              </div>

              <div className="flex-1">
                <EChartBox
                  option={chartTab === 'inventory_cov' ? invCovOption : lineLoadOption}
                  height={380}
                />
              </div>
            </div>
          </section>

          {/* 2.3 应急对策量化权衡矩阵 */}
          {tradeoffRes && (
            <section className="surface-card p-4">
              <div className="flex flex-wrap items-center justify-between gap-2 border-b border-[var(--border-subtle)] pb-3">
                <div className="flex items-center gap-2">
                  <AlertTriangle className="h-4 w-4 text-[var(--accent-primary)]" />
                  <div>
                    <h3 className="text-sm font-semibold">应急对策量化权衡矩阵</h3>
                    <p className="text-[11px] text-[var(--text-muted)]">
                      目标预警：
                      {tradeoffRes.target_alert
                        ? `${tradeoffRes.target_alert.alert_id} (${tradeoffRes.target_alert.summary_zh})`
                        : '常规网络韧性预案'}
                      · 总耗时 {tradeoffRes.tradeoff_report.total_elapsed_seconds.toFixed(2)}s
                    </p>
                  </div>
                </div>

                {recommendedOutcome && (
                  <div className="rounded-md bg-[var(--positive-soft)] px-3 py-1.5 text-xs font-medium text-[var(--positive)]">
                    推荐方案：{recommendedOutcome.name}（净收益 ¥
                    {Math.round(recommendedOutcome.net_benefit_cny).toLocaleString('zh-CN')} · ROI{' '}
                    {recommendedOutcome.roi_ratio.toFixed(2)}x）
                  </div>
                )}
              </div>

              <div className="mt-3 grid grid-cols-1 gap-4 xl:grid-cols-12">
                <div className="xl:col-span-5">
                  <EChartBox option={tradeoffChartOption} height={300} />
                </div>

                <div className="overflow-x-auto xl:col-span-7">
                  <table className="w-full text-left text-xs">
                    <thead>
                      <tr className="border-b border-[var(--border-subtle)] text-[var(--text-muted)]">
                        <th className="py-2 pr-2">对策方案</th>
                        <th className="py-2 pr-2 text-right">追加成本</th>
                        <th className="py-2 pr-2 text-right">OTIF 前→后</th>
                        <th className="py-2 pr-2 text-right">减损订单</th>
                        <th className="py-2 pr-2 text-right">挽回价值</th>
                        <th className="py-2 pr-2 text-right">净收益</th>
                        <th className="py-2 pr-2 text-right">ROI</th>
                        <th className="py-2 text-right">剩余危急</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-[var(--border-subtle)]">
                      {tradeoffRes.tradeoff_report.outcomes.map((o) => {
                        const isRec = o.action_id === recommendedId
                        return (
                          <tr
                            key={o.action_id}
                            className={isRec ? 'bg-[var(--positive-soft)]' : undefined}
                          >
                            <td className="py-2 pr-2">
                              <div className="flex items-center gap-1.5 font-medium text-[var(--text-primary)]">
                                <span>{o.name}</span>
                                {isRec && (
                                  <span className="rounded bg-[var(--positive)] px-1.5 py-0.5 text-[10px] font-semibold text-white">
                                    推荐
                                  </span>
                                )}
                              </div>
                              <div className="mono text-[10px] text-[var(--text-muted)]">
                                {o.action_type}
                              </div>
                            </td>
                            <td className="num py-2 pr-2 text-right">
                              ¥{Math.round(o.incremental_action_cost_cny).toLocaleString('zh-CN')}
                            </td>
                            <td className="num py-2 pr-2 text-right">
                              {(o.otif_before * 100).toFixed(1)}% → {(o.otif_after * 100).toFixed(1)}%
                            </td>
                            <td className="num py-2 pr-2 text-right">{o.saved_stockout_orders}</td>
                            <td className="num py-2 pr-2 text-right text-[var(--accent-primary)]">
                              ¥{Math.round(o.recovered_value_cny).toLocaleString('zh-CN')}
                            </td>
                            <td
                              className={`num py-2 pr-2 text-right font-semibold ${
                                o.net_benefit_cny >= 0
                                  ? 'text-[var(--positive)]'
                                  : 'text-[var(--danger)]'
                              }`}
                            >
                              ¥{Math.round(o.net_benefit_cny).toLocaleString('zh-CN')}
                            </td>
                            <td className="num py-2 pr-2 text-right">{o.roi_ratio.toFixed(2)}x</td>
                            <td className="num py-2 text-right">{o.remaining_critical_alerts}</td>
                          </tr>
                        )
                      })}
                    </tbody>
                  </table>
                </div>
              </div>
            </section>
          )}

          {/* 2.4 库存投影明细表 */}
          <section className="surface-card p-4">
            <div className="mb-2 flex items-center justify-between gap-2">
              <h3 className="text-sm font-semibold">
                站点库存投影明细 ({displayedInvRows.length} 行)
              </h3>
              <label className="inline-flex cursor-pointer items-center gap-1.5 text-xs text-[var(--text-secondary)]">
                <input
                  type="checkbox"
                  checked={onlyBreachRows}
                  onChange={(e) => setOnlyBreachRows(e.target.checked)}
                />
                <span>仅显示低于安全库存 (覆盖率 &lt; 100%)</span>
              </label>
            </div>
            <div className="max-h-72 overflow-auto">
              <table className="w-full text-left text-xs">
                <thead className="sticky top-0 bg-[var(--bg-surface)]">
                  <tr className="border-b border-[var(--border-subtle)] text-[var(--text-muted)]">
                    <th className="py-1.5 pr-2">站点</th>
                    <th className="py-1.5 pr-2">类型</th>
                    <th className="py-1.5 pr-2">SKU</th>
                    <th className="py-1.5 pr-2 text-right">可用初态</th>
                    <th className="py-1.5 pr-2 text-right">在途量</th>
                    <th className="py-1.5 pr-2 text-right">预计需求</th>
                    <th className="py-1.5 pr-2 text-right">预计期末</th>
                    <th className="py-1.5 pr-2 text-right">安全库存 S</th>
                    <th className="py-1.5 text-right">安全覆盖率</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-[var(--border-subtle)]">
                  {displayedInvRows.map((r, idx) => (
                    <tr key={`${r.site_id}_${r.sku_id}_${idx}`}>
                      <td className="mono py-1.5 pr-2 font-medium">{r.site_id}</td>
                      <td className="py-1.5 pr-2 text-[var(--text-muted)]">{r.site_type}</td>
                      <td className="mono py-1.5 pr-2">{r.sku_id}</td>
                      <td className="num py-1.5 pr-2 text-right">{r.initial_effective_qty}</td>
                      <td className="num py-1.5 pr-2 text-right">{r.in_transit_qty}</td>
                      <td className="num py-1.5 pr-2 text-right">{r.projected_demand_qty}</td>
                      <td className="num py-1.5 pr-2 text-right font-medium">
                        {r.projected_ending_qty}
                      </td>
                      <td className="num py-1.5 pr-2 text-right">{r.safety_stock_s}</td>
                      <td
                        className={`num py-1.5 text-right font-semibold ${
                          r.ss_coverage_ratio < 0.5
                            ? 'text-[var(--danger)]'
                            : r.ss_coverage_ratio < 1.0
                              ? 'text-[var(--warning)]'
                              : 'text-[var(--positive)]'
                        }`}
                      >
                        {(r.ss_coverage_ratio * 100).toFixed(1)}%
                      </td>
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
