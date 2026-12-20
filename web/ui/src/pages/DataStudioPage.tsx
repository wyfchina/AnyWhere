import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import type { EChartsOption } from 'echarts'
import {
  CheckCircle2,
  ClipboardPaste,
  Copy,
  Database,
  Pencil,
  Play,
  Plus,
  Redo2,
  RotateCcw,
  Save,
  ShieldCheck,
  SlidersHorizontal,
  Sparkles,
  Table2,
  Trash2,
  Undo2,
  Upload,
  XCircle,
} from 'lucide-react'
import { useMemo, useState } from 'react'
import { ApiError, apiClient } from '../api/client'
import type {
  AsyncJob,
  CalibrationSignoffResult,
  InputValidationReport,
  ProjectItem,
  ScenarioNode,
  TableColumnSchema,
  UpdateTableResponse,
  ValidationIssue,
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
  { id: 'supply_edges', label: 'supply_edges · 采购供应图边' },
  { id: 'manufacturing_edges', label: 'manufacturing_edges · 制造加工图边' },
  { id: 'distribution_edges', label: 'distribution_edges · 分拨履约图边' },
  { id: 'production_lines', label: 'production_lines · 产线资源' },
  { id: 'changeover_matrix', label: 'changeover_matrix · 换型矩阵' },
  { id: 'transport_lanes', label: 'transport_lanes · 运输与费率' },
  { id: 'fleets', label: 'fleets · 车队配置' },
  { id: 'inventory_policies', label: 'inventory_policies · 库存策略' },
  { id: 'sourcing_rules', label: 'sourcing_rules · 寻源规则' },
  { id: 'demand_orders', label: 'demand_orders · 客户订单' },
  { id: 'facility_expenses', label: 'facility_expenses · 场地费用' },
  { id: 'events', label: 'events · 风险事件' },
  { id: 'supplier_catalog', label: 'supplier_catalog · 供应清单(兼容旧表)' },
]

function parseSpreadsheetPaste(
  rawText: string,
  columns: string[],
  schema: TableColumnSchema[],
): Array<Record<string, unknown>> {
  const lines = rawText
    .replace(/\r\n/g, '\n')
    .replace(/\r/g, '\n')
    .split('\n')
    .filter((ln) => ln.trim().length > 0)
  if (lines.length === 0 || columns.length === 0) return []

  const delim = lines[0].includes('\t') ? '\t' : ','
  const splitLine = (ln: string) => ln.split(delim).map((cell) => cell.trim())
  const firstCells = splitLine(lines[0])
  const colSet = new Set(columns)
  const matchedHeaders = firstCells.filter((c) => colSet.has(c)).length
  const hasHeader = matchedHeaders >= Math.min(2, columns.length)
  const mappedCols = hasHeader ? firstCells : columns
  const dataLines = hasHeader ? lines.slice(1) : lines
  const schemaByName = new Map(schema.map((s) => [s.name, s]))

  return dataLines.map((ln) => {
    const cells = splitLine(ln)
    const row: Record<string, unknown> = {}
    for (const c of columns) {
      const s = schemaByName.get(c)
      row[c] = s && s.type !== 'string' && !s.nullable ? 0 : s?.nullable ? null : ''
    }
    mappedCols.forEach((colName, i) => {
      if (!colSet.has(colName) || i >= cells.length) return
      const raw = cells[i]
      const s = schemaByName.get(colName)
      if (raw === '') {
        row[colName] = s?.nullable ? null : ''
      } else {
        row[colName] = raw
      }
    })
    return row
  })
}

/** 字段是否必填：规范字段模型优先，未纳入首期的表回退到 ORM 推导的 nullable。 */
function isColumnRequired(col: TableColumnSchema | undefined): boolean {
  if (!col) return true
  if (typeof col.required === 'boolean') return col.required
  return !col.nullable
}

/** 把单条结构化问题渲染为一行可读文本。 */
function formatIssue(issue: ValidationIssue): string {
  const loc = [issue.table, issue.row_id, issue.field].filter(Boolean).join(' ')
  const rowNo = issue.row_index === null ? '' : `（第 ${issue.row_index + 1} 行）`
  return `[${issue.code}] ${loc}${rowNo}：${issue.message}`
}

/** 从接口错误中取出 P3.1 结构化校验报告（422 阻断保存时后端随 detail 返回）。 */
function extractReportFromError(err: unknown): InputValidationReport | null {
  if (!(err instanceof ApiError)) return null
  const detail = err.detail
  if (!detail || typeof detail !== 'object') return null
  const report = (detail as { report?: unknown }).report
  if (!report || typeof report !== 'object') return null
  const issues = (report as { issues?: unknown }).issues
  if (!Array.isArray(issues)) return null
  return report as InputValidationReport
}

export function DataStudioPage({
  project,
  scenarios,
  jobs,
  onRefreshAll,
}: DataStudioPageProps) {
  const qc = useQueryClient()
  const { theme, setJobsOpen, pushToast } = useWorkspaceStore()
  const isDark = theme === 'dark'
  const gridColor = isDark ? '#1f2937' : '#e5e7eb'

  const [activeTab, setActiveTab] = useState<StudioTab>('tables')
  const [scenarioId, setScenarioId] = useState<string>('')
  const effectiveScenarioId = scenarioId || scenarios[0]?.scenario_id || ''

  // Tab 1: 主数据表浏览与在线编辑
  const [tableName, setTableName] = useState<string>('sites')
  const [pageOffset, setPageOffset] = useState<number>(0)
  const pageLimit = 30
  const [editMode, setEditMode] = useState<boolean>(false)
  const [draftRows, setDraftRows] = useState<Array<Record<string, unknown>>>([])
  const [originalRows, setOriginalRows] = useState<Array<Record<string, unknown>>>([])
  const [pastStack, setPastStack] = useState<Array<Array<Record<string, unknown>>>>([])
  const [futureStack, setFutureStack] = useState<Array<Array<Record<string, unknown>>>>([])
  const [writeBackCsv, setWriteBackCsv] = useState<boolean>(false)
  const [pasteOpen, setPasteOpen] = useState<boolean>(false)
  const [pasteText, setPasteText] = useState<string>('')
  const [pasteMode, setPasteMode] = useState<'append' | 'replace'>('append')
  const [validationResult, setValidationResult] = useState<UpdateTableResponse | null>(null)
  const [validationReport, setValidationReport] = useState<InputValidationReport | null>(null)
  const [loadingEditor, setLoadingEditor] = useState<boolean>(false)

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

  const clearValidation = () => {
    setValidationResult(null)
    setValidationReport(null)
  }

  const resetEditorState = () => {
    setEditMode(false)
    setDraftRows([])
    setOriginalRows([])
    setPastStack([])
    setFutureStack([])
    setPasteOpen(false)
    setPasteText('')
    clearValidation()
  }

  const enterEditMode = async () => {
    if (!project || !effectiveScenarioId) return
    setLoadingEditor(true)
    try {
      const full = await apiClient.getTablePreview(
        project.project_id,
        effectiveScenarioId,
        tableName,
        0,
        5000,
      )
      const cloned = full.rows.map((r) => ({ ...r }))
      setDraftRows(cloned)
      setOriginalRows(cloned.map((r) => ({ ...r })))
      setPastStack([])
      setFutureStack([])
      clearValidation()
      setEditMode(true)
    } catch (err) {
      pushToast('error', err instanceof Error ? err.message : '加载全表数据失败')
    } finally {
      setLoadingEditor(false)
    }
  }

  const pushDraft = (nextRows: Array<Record<string, unknown>>) => {
    setPastStack((prev) => [...prev.slice(-49), draftRows.map((r) => ({ ...r }))])
    setFutureStack([])
    setDraftRows(nextRows)
    clearValidation()
  }

  const handleUndo = () => {
    if (pastStack.length === 0) return
    const previous = pastStack[pastStack.length - 1]
    setPastStack((prev) => prev.slice(0, -1))
    setFutureStack((prev) => [...prev, draftRows.map((r) => ({ ...r }))])
    setDraftRows(previous)
    clearValidation()
  }

  const handleRedo = () => {
    if (futureStack.length === 0) return
    const next = futureStack[futureStack.length - 1]
    setFutureStack((prev) => prev.slice(0, -1))
    setPastStack((prev) => [...prev.slice(-49), draftRows.map((r) => ({ ...r }))])
    setDraftRows(next)
    clearValidation()
  }

  const handleDiscardEdits = () => {
    setDraftRows(originalRows.map((r) => ({ ...r })))
    setPastStack([])
    setFutureStack([])
    clearValidation()
  }

  const saveTableMutation = useMutation({
    mutationFn: (dryRun: boolean) =>
      apiClient.updateTable(project!.project_id, effectiveScenarioId, tableName, {
        rows: draftRows,
        dry_run: dryRun,
        write_back_csv: dryRun ? false : writeBackCsv,
      }),
    onSuccess: (res) => {
      setValidationResult(res)
      setValidationReport(res.report ?? null)
      if (res.dry_run) {
        const warnCount = res.warnings?.length ?? 0
        pushToast(
          res.valid ? 'success' : 'error',
          res.valid
            ? `体检通过（${res.row_count} 行可保存${warnCount > 0 ? `，${warnCount} 项警告需关注` : ''}）`
            : `检出 ${res.errors.length} 项校验错误`,
        )
        return
      }
      if (res.saved) {
        setOriginalRows(draftRows.map((r) => ({ ...r })))
        setPastStack([])
        setFutureStack([])
        pushToast(
          'success',
          res.written_csv_path
            ? `已保存 ${res.row_count} 行并回写 CSV`
            : `已保存 ${res.row_count} 行至工程库`,
        )
        void qc.invalidateQueries({ queryKey: ['studio-table'] })
        void qc.invalidateQueries({ queryKey: ['gis-network'] })
        void qc.invalidateQueries({ queryKey: ['sop-meta'] })
        void qc.invalidateQueries({ queryKey: ['sop-plan'] })
        onRefreshAll()
      }
    },
    onError: (err) => {
      const report = extractReportFromError(err)
      if (report) {
        // 阻断保存：保留结构化报告，供单元格级定位与警告留痕展示
        const errors = report.issues.filter((i) => i.severity === 'ERROR').map(formatIssue)
        const warnings = report.issues.filter((i) => i.severity === 'WARNING').map(formatIssue)
        setValidationReport(report)
        setValidationResult({
          valid: false,
          saved: false,
          dry_run: false,
          errors,
          warnings,
          report,
          row_count: draftRows.length,
        })
      }
      pushToast('error', err instanceof Error ? err.message : '保存失败')
    },
  })

  const hasUnsavedChanges = useMemo(
    () => editMode && JSON.stringify(draftRows) !== JSON.stringify(originalRows),
    [editMode, draftRows, originalRows],
  )

  // ---- P3.1：规范字段模型元数据与统一校验报告派生 ----
  const columnSchema = tableQuery.data?.column_schema ?? []
  const schemaByName = useMemo(
    () => new Map(columnSchema.map((s) => [s.name, s])),
    [columnSchema],
  )
  const referenceOptions = tableQuery.data?.reference_options ?? {}
  const tableMeta = tableQuery.data?.table_meta ?? null

  /** 当前表的问题列表（其他表的体检问题不参与本表单元格定位）。 */
  const tableIssues = useMemo(
    () => (validationReport?.issues ?? []).filter((i) => i.table === tableName),
    [validationReport, tableName],
  )
  /** 单元格级问题：`${row_index}|${field}` -> 问题列表。 */
  const cellIssues = useMemo(() => {
    const map = new Map<string, ValidationIssue[]>()
    for (const issue of tableIssues) {
      if (issue.row_index === null || !issue.field) continue
      const key = `${issue.row_index}|${issue.field}`
      const arr = map.get(key) ?? []
      arr.push(issue)
      map.set(key, arr)
    }
    return map
  }, [tableIssues])
  /** 行级问题（无字段定位，如表级/遗留规则）：row_index -> 问题列表。 */
  const rowIssues = useMemo(() => {
    const map = new Map<number, ValidationIssue[]>()
    for (const issue of tableIssues) {
      if (issue.row_index === null || issue.field) continue
      const arr = map.get(issue.row_index) ?? []
      arr.push(issue)
      map.set(issue.row_index, arr)
    }
    return map
  }, [tableIssues])
  const errorIssues = useMemo(() => tableIssues.filter((i) => i.severity === 'ERROR'), [tableIssues])
  const warningIssues = useMemo(() => tableIssues.filter((i) => i.severity === 'WARNING'), [tableIssues])
  const infoIssues = useMemo(() => tableIssues.filter((i) => i.severity === 'INFO'), [tableIssues])
  /** 其他表的问题（跨表体检命中，提示但不定位到本表单元格）。 */
  const otherTableIssues = useMemo(
    () => (validationReport?.issues ?? []).filter((i) => i.table !== tableName),
    [validationReport, tableName],
  )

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
              resetEditorState()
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

      {/* Tab 1: 主数据在线编辑器 */}
      {activeTab === 'tables' && (
        <section className="surface-card space-y-3 p-4">
          <div className="flex flex-wrap items-center justify-between gap-3 border-b border-[var(--border-subtle)] pb-3">
            <div className="flex flex-wrap items-center gap-2 text-xs">
              <Database className="h-4 w-4 text-[var(--accent-primary)]" />
              <select
                value={tableName}
                onChange={(e) => {
                  setTableName(e.target.value)
                  setPageOffset(0)
                  resetEditorState()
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
                共 {editMode ? draftRows.length : (tableQuery.data?.total_rows ?? 0)} 行
              </span>
              {tableQuery.data?.locally_edited && (
                <span className="rounded-full bg-[var(--warning-soft)] px-2 py-0.5 text-[11px] font-medium text-[var(--warning)]">
                  已本地编辑 · 未回写 CSV
                </span>
              )}
              {hasUnsavedChanges && (
                <span className="rounded-full bg-[var(--accent-primary-soft)] px-2 py-0.5 text-[11px] font-medium text-[var(--accent-primary)]">
                  有未保存修改
                </span>
              )}
              {tableMeta ? (
                <span
                  className="rounded-full bg-[var(--positive-soft)] px-2 py-0.5 text-[11px] font-medium text-[var(--positive)]"
                  title={`${tableMeta.display_name}｜规则来源：${tableMeta.source}`}
                >
                  规范字段模型已覆盖 · 主键 {tableMeta.key_fields.join(' + ')}
                </span>
              ) : (
                <span
                  className="rounded-full bg-[var(--bg-surface-muted)] px-2 py-0.5 text-[11px] font-medium text-[var(--text-muted)]"
                  title="该实体未纳入首期规范字段模型，仍由遗留校验器覆盖（规则迁移列第二批）"
                >
                  未纳入首期字段模型（遗留校验）
                </span>
              )}
            </div>

            <div className="flex flex-wrap items-center gap-2 text-xs">
              {!editMode ? (
                <>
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
                      ? `${tableQuery.data.total_rows === 0 ? 0 : pageOffset + 1}–${Math.min(pageOffset + pageLimit, tableQuery.data.total_rows)} / ${tableQuery.data.total_rows}`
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
                  <button
                    type="button"
                    disabled={!project || !effectiveScenarioId || loadingEditor}
                    onClick={() => void enterEditMode()}
                    className="inline-flex h-8 items-center gap-1.5 rounded-md bg-[var(--accent-primary)] px-3 font-medium text-white hover:bg-[var(--accent-primary-hover)] disabled:opacity-50"
                  >
                    <Pencil className="h-3.5 w-3.5" />
                    {loadingEditor ? '载入全表...' : '开启在线编辑'}
                  </button>
                </>
              ) : (
                <button
                  type="button"
                  onClick={resetEditorState}
                  className="inline-flex h-8 items-center gap-1.5 rounded-md border border-[var(--border-subtle)] bg-[var(--bg-canvas)] px-3 font-medium text-[var(--text-secondary)] hover:bg-[var(--bg-surface-muted)]"
                >
                  退出编辑（回只读）
                </button>
              )}
            </div>
          </div>

          {editMode && tableQuery.data && (
            <div className="space-y-3 rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-canvas)] p-3 text-xs">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex flex-wrap items-center gap-2">
                  <button
                    type="button"
                    onClick={() => {
                      const cols = tableQuery.data?.columns ?? []
                      const schemaMap = new Map(
                        (tableQuery.data?.column_schema ?? []).map((s) => [s.name, s]),
                      )
                      const blank: Record<string, unknown> = {}
                      for (const col of cols) {
                        const s = schemaMap.get(col)
                        blank[col] = s && s.type !== 'string' && !s.nullable ? 0 : s?.nullable ? null : ''
                      }
                      pushDraft([...draftRows, blank])
                    }}
                    className="inline-flex h-7 items-center gap-1 rounded border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-2.5 font-medium hover:border-[var(--accent-primary)]"
                  >
                    <Plus className="h-3.5 w-3.5" />
                    新增行
                  </button>
                  <button
                    type="button"
                    onClick={() => setPasteOpen((v) => !v)}
                    className={`inline-flex h-7 items-center gap-1 rounded border px-2.5 font-medium ${
                      pasteOpen
                        ? 'border-[var(--accent-primary)] bg-[var(--accent-primary-soft)] text-[var(--accent-primary)]'
                        : 'border-[var(--border-subtle)] bg-[var(--bg-surface)]'
                    }`}
                  >
                    <ClipboardPaste className="h-3.5 w-3.5" />
                    Excel 粘贴导入
                  </button>
                  <button
                    type="button"
                    disabled={pastStack.length === 0}
                    onClick={handleUndo}
                    className="inline-flex h-7 items-center gap-1 rounded border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-2 disabled:opacity-40"
                  >
                    <Undo2 className="h-3.5 w-3.5" />
                    撤销
                  </button>
                  <button
                    type="button"
                    disabled={futureStack.length === 0}
                    onClick={handleRedo}
                    className="inline-flex h-7 items-center gap-1 rounded border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-2 disabled:opacity-40"
                  >
                    <Redo2 className="h-3.5 w-3.5" />
                    重做
                  </button>
                  <button
                    type="button"
                    disabled={!hasUnsavedChanges}
                    onClick={handleDiscardEdits}
                    className="inline-flex h-7 items-center gap-1 rounded border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-2 text-[var(--text-muted)] disabled:opacity-40"
                  >
                    <RotateCcw className="h-3.5 w-3.5" />
                    放弃改动
                  </button>
                </div>

                <div className="flex flex-wrap items-center gap-2.5">
                  <label
                    className="inline-flex cursor-pointer items-center gap-1.5 text-[11px] text-[var(--text-secondary)]"
                    title={
                      tableQuery.data.csv_file
                        ? `勾选后将覆盖 cases/<case_id>/base/${tableQuery.data.csv_file}`
                        : '同时回写案例 CSV 文件'
                    }
                  >
                    <input
                      type="checkbox"
                      checked={writeBackCsv}
                      onChange={(e) => setWriteBackCsv(e.target.checked)}
                    />
                    <span>同时回写案例 base/{tableQuery.data.csv_file || `${tableName}.csv`}</span>
                  </label>

                  <button
                    type="button"
                    disabled={saveTableMutation.isPending}
                    onClick={() => saveTableMutation.mutate(true)}
                    className="inline-flex h-7 items-center gap-1 rounded border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-2.5 font-medium hover:border-[var(--accent-primary)] disabled:opacity-50"
                  >
                    <ShieldCheck className="h-3.5 w-3.5 text-[var(--accent-primary)]" />
                    保存前体检
                  </button>
                  <button
                    type="button"
                    disabled={saveTableMutation.isPending}
                    onClick={() => saveTableMutation.mutate(false)}
                    className="inline-flex h-7 items-center gap-1 rounded bg-[var(--accent-primary)] px-3 font-medium text-white hover:bg-[var(--accent-primary-hover)] disabled:opacity-50"
                  >
                    <Save className="h-3.5 w-3.5" />
                    {saveTableMutation.isPending ? '保存校验中...' : '保存入库'}
                  </button>
                </div>
              </div>

              {pasteOpen && (
                <div className="space-y-2 rounded-md border border-dashed border-[var(--border-strong)] bg-[var(--bg-surface)] p-3">
                  <div className="flex flex-wrap items-center justify-between gap-2 text-[11px] text-[var(--text-secondary)]">
                    <span>从 Excel 复制行（含表头或纯数据列）粘贴到下方（支持 Tab / 逗号分隔）</span>
                    <div className="flex items-center gap-2">
                      <select
                        value={pasteMode}
                        onChange={(e) => setPasteMode(e.target.value as 'append' | 'replace')}
                        className="h-7 rounded border border-[var(--border-subtle)] bg-[var(--bg-canvas)] px-2 text-xs"
                      >
                        <option value="append">追加到末尾</option>
                        <option value="replace">替换当前全表</option>
                      </select>
                      <button
                        type="button"
                        onClick={() => {
                          const parsed = parseSpreadsheetPaste(
                            pasteText,
                            tableQuery.data?.columns ?? [],
                            tableQuery.data?.column_schema ?? [],
                          )
                          if (parsed.length === 0) {
                            pushToast('error', '未识别到有效行数据')
                            return
                          }
                          pushDraft(pasteMode === 'replace' ? parsed : [...draftRows, ...parsed])
                          setPasteText('')
                          setPasteOpen(false)
                          pushToast('info', `已导入 ${parsed.length} 行，请点击「保存前体检」或「保存入库」`)
                        }}
                        className="h-7 rounded bg-[var(--accent-primary)] px-3 font-medium text-white"
                      >
                        解析写入草稿
                      </button>
                    </div>
                  </div>
                  <textarea
                    rows={4}
                    value={pasteText}
                    onChange={(e) => setPasteText(e.target.value)}
                    placeholder={`支持直接粘贴 Excel 复制内容，列名：${(tableQuery.data?.columns ?? []).slice(0, 6).join(' / ')}...`}
                    className="mono w-full rounded border border-[var(--border-subtle)] bg-[var(--bg-canvas)] p-2 text-[11px] outline-none focus:border-[var(--accent-primary)]"
                  />
                </div>
              )}

              {validationResult && (
                <div
                  className={`space-y-2 rounded-md border px-3 py-2 text-xs ${
                    validationResult.valid
                      ? 'border-[var(--positive)]/40 bg-[var(--positive-soft)] text-[var(--positive)]'
                      : 'border-[var(--danger)]/40 bg-[var(--danger-soft)] text-[var(--danger)]'
                  }`}
                >
                  {validationResult.valid ? (
                    <div className="flex items-center gap-2 font-medium">
                      <CheckCircle2 className="h-4 w-4 shrink-0" />
                      <span>
                        {validationResult.saved
                          ? `已成功保存 ${validationResult.row_count} 行${validationResult.written_csv_path ? `（已回写 ${validationResult.written_csv_path}）` : '（已锁定本地在线编辑，常规同步不覆盖）'}`
                          : `体检通过：共 ${validationResult.row_count} 行符合规范字段模型约束`}
                      </span>
                    </div>
                  ) : (
                    <div className="flex items-center gap-2 font-semibold">
                      <XCircle className="h-4 w-4 shrink-0" />
                      <span>
                        校验未通过（错误 {errorIssues.length} 项，已阻止写入；存在错误时不可保存、确认或运行）：
                      </span>
                    </div>
                  )}

                  {errorIssues.length > 0 && (
                    <ul className="list-disc space-y-0.5 pl-6 text-[11px]">
                      {errorIssues.slice(0, 12).map((issue, idx) => (
                        <li key={`e-${idx}`} title={issue.hint}>
                          {formatIssue(issue)}
                        </li>
                      ))}
                      {errorIssues.length > 12 && (
                        <li className="text-[var(--text-muted)]">……其余 {errorIssues.length - 12} 项错误已省略</li>
                      )}
                    </ul>
                  )}

                  {warningIssues.length > 0 && (
                    <div className="rounded border border-[var(--warning)]/40 bg-[var(--warning-soft)] px-2 py-1.5 text-[var(--warning)]">
                      <div className="font-medium">
                        警告 {warningIssues.length} 项（不阻断保存，但必须展示并留痕）：
                      </div>
                      <ul className="list-disc space-y-0.5 pl-5 text-[11px]">
                        {warningIssues.slice(0, 8).map((issue, idx) => (
                          <li key={`w-${idx}`} title={issue.hint}>
                            {formatIssue(issue)}
                          </li>
                        ))}
                        {warningIssues.length > 8 && (
                          <li className="opacity-80">……其余 {warningIssues.length - 8} 项警告已省略</li>
                        )}
                      </ul>
                    </div>
                  )}

                  {infoIssues.length > 0 && (
                    <div className="rounded border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-2 py-1.5 text-[var(--text-secondary)]">
                      <div className="font-medium">提示 {infoIssues.length} 项（仅提示，不阻断）：</div>
                      <ul className="list-disc space-y-0.5 pl-5 text-[11px]">
                        {infoIssues.slice(0, 6).map((issue, idx) => (
                          <li key={`i-${idx}`} title={issue.hint}>
                            {formatIssue(issue)}
                          </li>
                        ))}
                        {infoIssues.length > 6 && (
                          <li className="opacity-80">……其余 {infoIssues.length - 6} 项提示已省略</li>
                        )}
                      </ul>
                    </div>
                  )}

                  {otherTableIssues.length > 0 && (
                    <div className="rounded border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-2 py-1.5 text-[var(--text-secondary)]">
                      <div className="font-medium">
                        其他表体检问题 {otherTableIssues.length} 项（跨表校验命中，需在对应表修复）：
                      </div>
                      <ul className="list-disc space-y-0.5 pl-5 text-[11px]">
                        {otherTableIssues.slice(0, 6).map((issue, idx) => (
                          <li key={`o-${idx}`} title={issue.hint}>
                            {formatIssue(issue)}
                          </li>
                        ))}
                      </ul>
                    </div>
                  )}
                </div>
              )}
            </div>
          )}

          <div className="mt-2 max-h-[540px] overflow-auto">
            {tableQuery.isLoading ? (
              <div className="py-10 text-center text-xs text-[var(--text-muted)]">
                正在读取规范工程表...
              </div>
            ) : !tableQuery.data || (!editMode && tableQuery.data.rows.length === 0) ? (
              <div className="py-10 text-center text-xs text-[var(--text-muted)]">
                当前表为空或尚未入库（可点击右上角「开启在线编辑」新增数据）
              </div>
            ) : editMode ? (
              <table className="w-full border-collapse text-xs">
                <thead className="sticky top-0 z-10">
                  <tr className="border-b border-[var(--border-subtle)] bg-[var(--bg-surface-muted)] text-[var(--text-secondary)]">
                    <th className="w-16 whitespace-nowrap px-2 py-2 text-center font-semibold">操作</th>
                    {tableQuery.data.columns.map((col) => {
                      const meta = schemaByName.get(col)
                      const required = isColumnRequired(meta)
                      return (
                        <th
                          key={col}
                          className="whitespace-nowrap px-2 py-2 text-left font-semibold"
                          title={meta?.description || undefined}
                        >
                          <div className="mono flex items-center gap-1">
                            <span>{col}</span>
                            {required && (
                              <span className="text-[var(--danger)]" title="必填字段">
                                *
                              </span>
                            )}
                            {meta?.key && (
                              <span className="rounded bg-[var(--accent-primary-soft)] px-1 text-[10px] font-medium text-[var(--accent-primary)]">
                                主键
                              </span>
                            )}
                          </div>
                          <div className="text-[10px] font-normal text-[var(--text-muted)]">
                            {meta?.display_name ?? ''}
                            {meta?.unit ? `（${meta.unit}）` : ''}
                          </div>
                        </th>
                      )
                    })}
                  </tr>
                </thead>
                <tbody className="divide-y divide-[var(--border-subtle)]">
                  {draftRows.map((row, rIdx) => {
                    const orig = originalRows[rIdx]
                    const rowLevelIssues = rowIssues.get(rIdx) ?? []
                    return (
                      <tr key={rIdx} className="hover:bg-[var(--bg-surface-hover)]">
                        <td className="whitespace-nowrap px-2 py-1 text-center">
                          <div className="inline-flex items-center gap-1">
                            <button
                              type="button"
                              title="复制该行"
                              onClick={() => {
                                const next = [...draftRows]
                                next.splice(rIdx + 1, 0, { ...row })
                                pushDraft(next)
                              }}
                              className="rounded p-1 text-[var(--text-muted)] hover:bg-[var(--bg-surface-muted)] hover:text-[var(--text-primary)]"
                            >
                              <Copy className="h-3.5 w-3.5" />
                            </button>
                            <button
                              type="button"
                              title="删除该行"
                              onClick={() => {
                                pushDraft(draftRows.filter((_, i) => i !== rIdx))
                              }}
                              className="rounded p-1 text-[var(--text-muted)] hover:bg-[var(--danger-soft)] hover:text-[var(--danger)]"
                            >
                              <Trash2 className="h-3.5 w-3.5" />
                            </button>
                            {rowLevelIssues.length > 0 && (
                              <span
                                title={rowLevelIssues.map(formatIssue).join('\n')}
                                className="rounded bg-[var(--danger-soft)] px-1 text-[10px] font-medium text-[var(--danger)]"
                              >
                                行问题 {rowLevelIssues.length}
                              </span>
                            )}
                          </div>
                        </td>
                        {tableQuery.data!.columns.map((col) => {
                          const v = row[col]
                          const strVal = v === null || v === undefined ? '' : String(v)
                          const origStr =
                            orig && orig[col] !== null && orig[col] !== undefined ? String(orig[col]) : ''
                          const dirty = !orig || strVal !== origStr
                          const meta = schemaByName.get(col)
                          const required = isColumnRequired(meta)
                          const issues = cellIssues.get(`${rIdx}|${col}`) ?? []
                          const hasError = issues.some((i) => i.severity === 'ERROR')
                          const hasWarning = !hasError && issues.some((i) => i.severity === 'WARNING')
                          const issueTitle = issues
                            .map((i) => `[${i.code}] ${i.message}${i.hint ? `（${i.hint}）` : ''}`)
                            .join('\n')
                          const readOnly = meta?.editable === false
                          const enumOptions = meta?.enum ?? null
                          const refOptions = meta?.references ? referenceOptions[col] : undefined
                          const borderCls = hasError
                            ? 'border-[var(--danger)] bg-[var(--danger-soft)]/40'
                            : hasWarning
                              ? 'border-[var(--warning)] bg-[var(--warning-soft)]/40'
                              : dirty
                                ? 'border-[var(--accent-primary)]/60 bg-[var(--accent-primary-soft)]/35'
                                : 'border-[var(--border-subtle)] bg-[var(--bg-canvas)]'
                          const applyCell = (nextVal: string) => {
                            const nextRows = draftRows.map((r, i) =>
                              i === rIdx ? { ...r, [col]: nextVal === '' ? null : nextVal } : r,
                            )
                            pushDraft(nextRows)
                          }
                          return (
                            <td key={col} className="px-1.5 py-1 align-top">
                              {enumOptions && enumOptions.length > 0 ? (
                                <select
                                  value={strVal}
                                  disabled={readOnly}
                                  onChange={(e) => applyCell(e.target.value)}
                                  title={issueTitle || meta?.description || undefined}
                                  className={`h-7 min-w-[100px] w-full rounded border px-2 text-xs outline-none focus:border-[var(--accent-primary)] ${borderCls}`}
                                >
                                  {!required && <option value="">（空）</option>}
                                  {enumOptions.map((opt) => (
                                    <option key={opt} value={opt}>
                                      {opt}
                                    </option>
                                  ))}
                                  {strVal !== '' && !enumOptions.includes(strVal) && (
                                    <option value={strVal}>{strVal}（不在枚举内）</option>
                                  )}
                                </select>
                              ) : (
                                <>
                                  <input
                                    type="text"
                                    value={strVal}
                                    readOnly={readOnly}
                                    list={
                                      refOptions && refOptions.length > 0
                                        ? `ref-${tableName}-${col}`
                                        : undefined
                                    }
                                    onChange={(e) => applyCell(e.target.value)}
                                    title={issueTitle || meta?.description || undefined}
                                    className={`h-7 min-w-[100px] w-full rounded border px-2 text-xs outline-none focus:border-[var(--accent-primary)] ${borderCls} ${
                                      readOnly ? 'cursor-not-allowed opacity-60' : ''
                                    }`}
                                  />
                                  {refOptions && refOptions.length > 0 && (
                                    <datalist id={`ref-${tableName}-${col}`}>
                                      {refOptions.map((opt) => (
                                        <option key={opt} value={opt} />
                                      ))}
                                    </datalist>
                                  )}
                                </>
                              )}
                              {issues.length > 0 && (
                                <div
                                  className={`mt-0.5 text-[10px] leading-tight ${
                                    hasError
                                      ? 'text-[var(--danger)]'
                                      : hasWarning
                                        ? 'text-[var(--warning)]'
                                        : 'text-[var(--text-muted)]'
                                  }`}
                                >
                                  {issues[0].code}：{issues[0].message}
                                  {issues.length > 1 ? `（+${issues.length - 1}）` : ''}
                                </div>
                              )}
                            </td>
                          )
                        })}
                      </tr>
                    )
                  })}
                </tbody>
              </table>
            ) : (
              <table className="w-full border-collapse text-xs">
                <thead className="sticky top-0">
                  <tr className="border-b border-[var(--border-subtle)] bg-[var(--bg-surface-muted)] text-[var(--text-secondary)]">
                    {tableQuery.data.columns.map((col) => {
                      const meta = schemaByName.get(col)
                      return (
                        <th
                          key={col}
                          className="whitespace-nowrap px-3 py-2 text-left font-semibold"
                          title={meta?.description || undefined}
                        >
                          <div className="mono">{col}</div>
                          <div className="text-[10px] font-normal text-[var(--text-muted)]">
                            {meta?.display_name ?? ''}
                            {meta?.unit ? `（${meta.unit}）` : ''}
                          </div>
                        </th>
                      )
                    })}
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
