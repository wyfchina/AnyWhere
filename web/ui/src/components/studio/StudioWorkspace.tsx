import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import {
  ClipboardPaste,
  Filter,
  Pencil,
  Plus,
  Redo2,
  RotateCcw,
  Save,
  Search,
  ShieldCheck,
  Undo2,
  X,
} from 'lucide-react'
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { ApiError, apiClient } from '../../api/client'
import type {
  InputValidationReport,
  ProjectItem,
  UpdateTableResponse,
  ValidationIssue,
} from '../../api/types'
import { useWorkspaceStore } from '../../store/workspaceStore'
import { StudioDataGrid } from './StudioDataGrid'
import { StudioInspectorDrawer } from './StudioInspectorDrawer'
import { StudioObjectTree } from './StudioObjectTree'
import { StudioPendingPanel } from './StudioPendingPanel'
import type { StudioCrossData } from './StudioTableInspectors'
import { StudioValidationBar } from './StudioValidationBar'
import {
  CAPABILITY_META,
  STUDIO_NAV_GROUPS,
  capabilityOf,
  findNavItem,
  resolveVisibleColumns,
} from './studioNav'
import { blankRow, formatIssue, parseSpreadsheetPaste, parseTsvBlock } from './studioUtils'

interface StudioWorkspaceProps {
  project: ProjectItem | undefined
  scenarioId: string
  onSaved?: () => void
}

/** 中小表默认直接可编辑（≤ 500 行自动进入编辑态） */
const SMALL_TABLE_ROWS = 500
/** 在线编辑整体加载上限；超过则拒绝进入编辑态，避免静默截断 */
const FULL_LOAD_LIMIT = 5000
const PAGE_LIMIT = 30
const CROSS_TABLES = [
  'transport_lanes',
  'inventory_policies',
  'demand_orders',
  'bom',
  'supply_edges',
  'manufacturing_edges',
] as const

/** 业务视角下替换规范表名的业务名映射（由导航表派生，不维护第二份硬编码） */
const TABLE_LABELS: Record<string, string> = (() => {
  const map: Record<string, string> = {}
  const set = (table: string, label: string) => {
    if (table && !map[table]) map[table] = label
  }
  for (const group of STUDIO_NAV_GROUPS) {
    for (const item of group.items) {
      set(item.tableName, item.label)
      for (const tab of item.subTabs ?? []) set(tab.tableName, tab.label)
      for (const legacy of item.legacyTables ?? []) set(legacy.tableName, item.label)
      for (const planned of item.plannedNotes ?? []) set(planned.tableName, planned.label)
    }
  }
  return map
})()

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

/** 数据工坊三栏工作台：业务对象树 + 增强主网格 + 条件抽屉 + 底部校验状态条。 */
export function StudioWorkspace({ project, scenarioId, onSaved }: StudioWorkspaceProps) {
  const qc = useQueryClient()
  const { pushToast } = useWorkspaceStore()
  const projectId = project?.project_id ?? ''

  // ---- 选择与视图状态 ----
  const [tableName, setTableName] = useState<string>('sites')
  const [pageOffset, setPageOffset] = useState<number>(0)
  const [viewMode, setViewMode] = useState<'business' | 'engineering'>('business')
  const [columnMode, setColumnMode] = useState<'core' | 'all'>('core')
  const [filterText, setFilterText] = useState<string>('')

  // ---- 编辑态 ----
  const [editMode, setEditMode] = useState<boolean>(false)
  const [draftRows, setDraftRows] = useState<Array<Record<string, unknown>>>([])
  const [originalRows, setOriginalRows] = useState<Array<Record<string, unknown>>>([])
  const [pastStack, setPastStack] = useState<Array<Array<Record<string, unknown>>>>([])
  const [futureStack, setFutureStack] = useState<Array<Array<Record<string, unknown>>>>([])
  const [writeBackCsv, setWriteBackCsv] = useState<boolean>(false)
  const [pasteOpen, setPasteOpen] = useState<boolean>(false)
  const [pasteText, setPasteText] = useState<string>('')
  const [pasteMode, setPasteMode] = useState<'append' | 'replace'>('append')
  const [loadingEditor, setLoadingEditor] = useState<boolean>(false)

  // ---- 校验与同步状态 ----
  const [report, setReport] = useState<InputValidationReport | null>(null)
  /**
   * 保存响应的本地快路径：汇总刷新前先反映本次结果，汇总刷新后以持久化状态为准
   * （Slice C2：待同步状态已落库，跨进程与交接不丢失）。
   */
  const [localSync, setLocalSync] = useState<{
    table: string
    pending: boolean
    error: string | null
    at: number
  } | null>(null)

  // ---- 抽屉与定位 ----
  const [selectedRowIndex, setSelectedRowIndex] = useState<number | null>(null)
  const [focusedCell, setFocusedCell] = useState<{ rowIndex: number; field: string } | null>(null)
  const [drawerOpen, setDrawerOpen] = useState<boolean>(false)
  const [pendingJump, setPendingJump] = useState<ValidationIssue | null>(null)
  const autoEditKeyRef = useRef<string>('')

  // ---- 汇总（能力分级 / 行数 / 拓扑）----
  const summaryQuery = useQuery({
    queryKey: ['studio-tables-summary', projectId, scenarioId],
    queryFn: () => apiClient.getTablesSummary(projectId, scenarioId),
    enabled: Boolean(projectId && scenarioId),
  })
  const summaryReady = summaryQuery.isSuccess
  const summaryEntry = useMemo(
    () => summaryQuery.data?.tables.find((item) => item.table_name === tableName),
    [summaryQuery.data, tableName],
  )
  const isDbTable = summaryReady && summaryEntry?.db_editable === true
  const capability = capabilityOf(summaryEntry)

  // ---- P3.3 运行前输入硬门禁：确认状态与确认动作（服务端零绕过，无任何跳过开关）----
  const runGateQuery = useQuery({
    queryKey: ['run-gate', projectId, scenarioId],
    queryFn: () => apiClient.getRunGate(projectId, scenarioId),
    enabled: Boolean(projectId && scenarioId),
  })
  const confirmMutation = useMutation({
    mutationFn: () => apiClient.confirmScenarioInputs(projectId, scenarioId),
    onSuccess: () => {
      pushToast('success', '输入版本已确认，可启动运行')
      void qc.invalidateQueries({ queryKey: ['run-gate'] })
    },
    onError: (err) => {
      pushToast('error', err instanceof Error ? err.message : '确认输入版本失败')
      void qc.invalidateQueries({ queryKey: ['run-gate'] })
    },
  })
  /** Slice C2：持久化的「CSV 回写失败待同步」状态（汇总如实返回） */
  const persistedSyncPending = summaryEntry?.csv_sync_pending ?? false
  const persistedSyncError = summaryEntry?.csv_sync_error ?? null
  const csvSyncAttempts = summaryEntry?.csv_sync_attempts ?? 0
  const csvSyncLastAttemptAt = summaryEntry?.csv_sync_last_attempt_at ?? null
  const useLocalSync =
    localSync !== null &&
    localSync.table === tableName &&
    localSync.at >= (summaryQuery.dataUpdatedAt ?? 0)
  const csvSyncPending = useLocalSync ? localSync.pending : persistedSyncPending
  const csvSyncError = useLocalSync ? localSync.error : persistedSyncError

  // ---- 表预览（读态分页；编辑态整体加载）----
  const tableQuery = useQuery({
    queryKey: ['studio-table', projectId, scenarioId, tableName, pageOffset],
    queryFn: () => apiClient.getTablePreview(projectId, scenarioId, tableName, pageOffset, PAGE_LIMIT),
    enabled: Boolean(projectId && scenarioId && isDbTable),
  })

  const columns = tableQuery.data?.columns ?? []
  const columnSchema = tableQuery.data?.column_schema ?? []
  const schemaByName = useMemo(
    () => new Map(columnSchema.map((item) => [item.name, item])),
    [columnSchema],
  )
  /** 业务视角下替换规范列名的中文业务名映射（仅取规范字段模型已登记的中文名） */
  const fieldLabels = useMemo(() => {
    const map: Record<string, string> = {}
    for (const item of columnSchema) {
      if (item.display_name) map[item.name] = item.display_name
    }
    return map
  }, [columnSchema])
  const tableMeta = tableQuery.data?.table_meta ?? null
  /** 案例 CSV 映射：Q8-A 独立库表为空（保存只写工程库，不提供回写） */
  const csvFile = tableQuery.data?.csv_file ?? ''
  const hasCsvMapping = Boolean(csvFile)
  const referenceOptions = tableQuery.data?.reference_options ?? {}
  const referenceItems = tableQuery.data?.reference_items ?? {}
  const readRows = tableQuery.data?.rows ?? []
  const readTotalRows = tableQuery.data?.total_rows ?? 0
  const navItem = findNavItem(tableName)

  // ---- 跨表辅助数据（仅在需要前置预检 / 关联数量时加载）----
  const crossNeeded = drawerOpen && ['sites', 'inventory_policies', 'bom'].includes(tableName)
  const crossQuery = useQuery({
    queryKey: ['studio-cross', projectId, scenarioId],
    enabled: Boolean(projectId && scenarioId && crossNeeded),
    staleTime: 30_000,
    queryFn: async (): Promise<StudioCrossData> => {
      const results = await Promise.all(
        CROSS_TABLES.map((name) =>
          apiClient.getTablePreview(projectId, scenarioId, name, 0, FULL_LOAD_LIMIT),
        ),
      )
      const bundle: Record<string, Array<Record<string, unknown>>> = {}
      CROSS_TABLES.forEach((name, idx) => {
        bundle[name] = results[idx].rows
      })
      return bundle as unknown as StudioCrossData
    },
  })

  // ---- 编辑态进入 / 退出 ----
  // P3.3：从运行页门禁条跳回出错单元格时回填的门禁报告，需在「自动进入编辑态」之后仍然保留，
  // 故用 ref 记录「报告由门禁钉住」；仅在切表 / 切换工程情景 / 草稿改动 / 产生新报告时解除。
  const gateReportPinnedRef = useRef(false)
  const clearValidation = useCallback(() => {
    if (gateReportPinnedRef.current) return
    setReport(null)
  }, [])
  const unpinGateReport = useCallback(() => {
    gateReportPinnedRef.current = false
  }, [])

  const resetEditor = useCallback(() => {
    setEditMode(false)
    setDraftRows([])
    setOriginalRows([])
    setPastStack([])
    setFutureStack([])
    setPasteOpen(false)
    setPasteText('')
    // 回写勾选与具体表绑定：切换表 / 情景时必须复位，避免把上一张表的勾选带到无 CSV 映射的表
    setWriteBackCsv(false)
    unpinGateReport()
    clearValidation()
  }, [clearValidation, unpinGateReport])

  const enterEditMode = useCallback(async () => {
    if (!projectId || !scenarioId || !isDbTable || loadingEditor) return
    setLoadingEditor(true)
    try {
      const full = await apiClient.getTablePreview(projectId, scenarioId, tableName, 0, FULL_LOAD_LIMIT)
      if (full.total_rows > FULL_LOAD_LIMIT) {
        pushToast(
          'error',
          `该表 ${full.total_rows} 行，超过在线编辑上限 ${FULL_LOAD_LIMIT} 行；请改用 Excel 导入，避免静默截断`,
        )
        return
      }
      const cloned = full.rows.map((row) => ({ ...row }))
      setDraftRows(cloned)
      setOriginalRows(cloned.map((row) => ({ ...row })))
      setPastStack([])
      setFutureStack([])
      clearValidation()
      setEditMode(true)
    } catch (err) {
      pushToast('error', err instanceof Error ? err.message : '加载全表数据失败')
    } finally {
      setLoadingEditor(false)
    }
  }, [projectId, scenarioId, isDbTable, loadingEditor, tableName, pushToast, clearValidation])

  const switchTable = useCallback(
    (next: string, nextFilter?: string) => {
      if (next !== tableName) {
        resetEditor()
        setTableName(next)
        setPageOffset(0)
        setSelectedRowIndex(null)
        setFocusedCell(null)
        setDrawerOpen(false)
        setFilterText(nextFilter ?? '')
        return
      }
      if (nextFilter !== undefined) setFilterText(nextFilter)
    },
    [resetEditor, tableName],
  )

  // 工程 / 情景切换：清空编辑态与定位状态，避免跨情景残留草稿
  useEffect(() => {
    resetEditor()
    setSelectedRowIndex(null)
    setFocusedCell(null)
    setDrawerOpen(false)
    setPageOffset(0)
    setFilterText('')
    setPendingJump(null)
    autoEditKeyRef.current = ''
  }, [projectId, scenarioId, resetEditor])

  // 中小表默认直接可编辑
  useEffect(() => {
    if (!isDbTable || !tableQuery.data || editMode || loadingEditor) return
    if (readTotalRows > SMALL_TABLE_ROWS) return
    const key = `${projectId}|${scenarioId}|${tableName}`
    if (autoEditKeyRef.current === key) return
    autoEditKeyRef.current = key
    void enterEditMode()
  }, [
    isDbTable,
    tableQuery.data,
    readTotalRows,
    editMode,
    loadingEditor,
    projectId,
    scenarioId,
    tableName,
    enterEditMode,
  ])

  // ---- 草稿操作 ----
  const pushDraft = useCallback(
    (nextRows: Array<Record<string, unknown>>) => {
      setPastStack((prev) => [...prev.slice(-49), draftRows.map((row) => ({ ...row }))])
      setFutureStack([])
      setDraftRows(nextRows)
      unpinGateReport()
      clearValidation()
    },
    [draftRows, clearValidation, unpinGateReport],
  )

  const handleUndo = () => {
    if (pastStack.length === 0) return
    const previous = pastStack[pastStack.length - 1]
    setPastStack((prev) => prev.slice(0, -1))
    setFutureStack((prev) => [...prev, draftRows.map((row) => ({ ...row }))])
    setDraftRows(previous)
    unpinGateReport()
    clearValidation()
  }

  const handleRedo = () => {
    if (futureStack.length === 0) return
    const next = futureStack[futureStack.length - 1]
    setFutureStack((prev) => prev.slice(0, -1))
    setPastStack((prev) => [...prev.slice(-49), draftRows.map((row) => ({ ...row }))])
    setDraftRows(next)
    unpinGateReport()
    clearValidation()
  }

  const handleDiscardEdits = () => {
    setDraftRows(originalRows.map((row) => ({ ...row })))
    setPastStack([])
    setFutureStack([])
    unpinGateReport()
    clearValidation()
  }

  const handleCellChange = useCallback(
    (rowIndex: number, field: string, next: string) => {
      if (!editMode) return
      const nextRows = draftRows.map((row, idx) =>
        idx === rowIndex ? { ...row, [field]: next === '' ? null : next } : row,
      )
      pushDraft(nextRows)
    },
    [editMode, draftRows, pushDraft],
  )

  const handleAddRow = () => {
    pushDraft([...draftRows, blankRow(columns, columnSchema)])
    setSelectedRowIndex(draftRows.length)
    setDrawerOpen(true)
  }

  const handleCopyRow = (rowIndex: number) => {
    const source = draftRows[rowIndex]
    if (!source) return
    const next = [...draftRows]
    next.splice(rowIndex + 1, 0, { ...source })
    pushDraft(next)
  }

  const handleDeleteRow = (rowIndex: number) => {
    pushDraft(draftRows.filter((_, idx) => idx !== rowIndex))
    if (selectedRowIndex === rowIndex) setSelectedRowIndex(null)
  }

  const handlePasteBlock = useCallback(
    (rowIndex: number, field: string, text: string): boolean => {
      if (!editMode) return false
      const block = parseTsvBlock(text)
      if (block.length === 0) return false
      const { visible } = resolveVisibleColumns(tableName, columns, columnMode)
      const startCol = visible.indexOf(field)
      if (startCol < 0) return false
      const nextRows = draftRows.map((row) => ({ ...row }))
      let appended = 0
      block.forEach((cells, dr) => {
        const targetRow = rowIndex + dr
        if (targetRow >= nextRows.length) {
          nextRows.push(blankRow(columns, columnSchema))
          appended += 1
        }
        cells.forEach((value, dc) => {
          const targetCol = visible[startCol + dc]
          if (!targetCol) return
          nextRows[targetRow][targetCol] = value === '' ? null : value
        })
      })
      pushDraft(nextRows)
      if (appended > 0) pushToast('info', `粘贴超出当前行数，已自动新增 ${appended} 行`)
      return true
    },
    [editMode, tableName, columns, columnMode, draftRows, columnSchema, pushDraft, pushToast],
  )

  const handleApplyPasteImport = () => {
    const parsed = parseSpreadsheetPaste(pasteText, columns, columnSchema)
    if (parsed.length === 0) {
      pushToast('error', '未识别到有效行数据')
      return
    }
    pushDraft(pasteMode === 'replace' ? parsed : [...draftRows, ...parsed])
    setPasteOpen(false)
    setPasteText('')
    pushToast('info', `已导入 ${parsed.length} 行，请点击「保存前体检」或「保存入库」`)
  }

  // ---- 保存 / 体检 / 回写重试 ----
  const saveMutation = useMutation({
    mutationFn: (opts: {
      dryRun: boolean
      rows?: Array<Record<string, unknown>>
      writeBack?: boolean
    }) =>
      apiClient.updateTable(projectId, scenarioId, tableName, {
        rows: opts.rows ?? draftRows,
        dry_run: opts.dryRun,
        write_back_csv: opts.dryRun
          ? false
          : (opts.writeBack ?? (hasCsvMapping && writeBackCsv)),
      }),
    onSuccess: (res, opts) => {
      unpinGateReport()
      setReport(res.report ?? null)
      if (opts.dryRun) {
        const warnCount = res.warnings?.length ?? 0
        pushToast(
          res.valid ? 'success' : 'error',
          res.valid
            ? `体检通过（${res.row_count} 行可保存${warnCount > 0 ? `，${warnCount} 项警告需关注` : ''}）`
            : `检出 ${res.errors.length} 项校验错误`,
        )
        return
      }
      if (!res.saved) return
      setLocalSync({
        table: tableName,
        pending: Boolean(res.csv_sync_pending),
        error: res.csv_sync_error ?? null,
        at: Date.now(),
      })
      if (editMode) {
        const submitted = opts.rows ?? draftRows
        setDraftRows(submitted.map((row) => ({ ...row })))
        setOriginalRows(submitted.map((row) => ({ ...row })))
        setPastStack([])
        setFutureStack([])
      }
      pushToast(
        res.csv_sync_pending ? 'info' : 'success',
        res.csv_sync_pending
          ? `已保存 ${res.row_count} 行至工程库，CSV 回写失败待同步`
          : res.written_csv_path
            ? `已保存 ${res.row_count} 行并回写 CSV`
            : `已保存 ${res.row_count} 行至工程库`,
      )
      void qc.invalidateQueries({ queryKey: ['studio-table'] })
      void qc.invalidateQueries({ queryKey: ['studio-tables-summary'] })
      void qc.invalidateQueries({ queryKey: ['studio-cross'] })
      void qc.invalidateQueries({ queryKey: ['gis-network'] })
      void qc.invalidateQueries({ queryKey: ['sop-meta'] })
      void qc.invalidateQueries({ queryKey: ['sop-plan'] })
      void qc.invalidateQueries({ queryKey: ['run-gate'] })
      onSaved?.()
    },
    onError: (err) => {
      const blocked = extractReportFromError(err)
      if (blocked) {
        // 阻断保存：保留结构化报告，供单元格级定位与警告留痕展示
        const errors = blocked.issues.filter((i) => i.severity === 'ERROR').map(formatIssue)
        const warnings = blocked.issues.filter((i) => i.severity === 'WARNING').map(formatIssue)
        unpinGateReport()
        setReport(blocked)
        const failed: UpdateTableResponse = {
          valid: false,
          saved: false,
          dry_run: false,
          errors,
          warnings,
          report: blocked,
          row_count: 0,
        }
        void failed
        pushToast(
          'error',
          `数据校验未通过：${errors.length} 项错误${warnings.length ? `、${warnings.length} 项警告` : ''}，已阻止写入`,
        )
        return
      }
      pushToast('error', err instanceof Error ? err.message : '保存失败')
    },
  })

  /** Slice C2：无本地草稿改动时，直接用工程库当前数据重新回写 CSV（不改动工程库）。 */
  const resyncMutation = useMutation({
    mutationFn: () => apiClient.resyncTableCsv(projectId, scenarioId, tableName),
    onSuccess: (res) => {
      setLocalSync({
        table: tableName,
        pending: Boolean(res.csv_sync_pending),
        error: res.csv_sync_error ?? null,
        at: Date.now(),
      })
      pushToast(
        res.csv_sync_pending ? 'info' : 'success',
        res.csv_sync_pending
          ? 'CSV 重新回写仍失败，待同步状态已更新（可稍后重试）'
          : `已从工程库重新回写 CSV（${res.row_count} 行）`,
      )
      void qc.invalidateQueries({ queryKey: ['studio-table'] })
      void qc.invalidateQueries({ queryKey: ['studio-tables-summary'] })
      void qc.invalidateQueries({ queryKey: ['studio-cross'] })
      void qc.invalidateQueries({ queryKey: ['run-gate'] })
      onSaved?.()
    },
    onError: (err) => {
      pushToast('error', err instanceof Error ? err.message : '重新回写失败')
    },
  })

  const handleRetryCsvSync = async () => {
    if (!isDbTable) return
    if (!hasCsvMapping) {
      pushToast('info', '该表无案例 CSV 映射，无需回写')
      return
    }
    const hasDraftChanges =
      editMode && JSON.stringify(draftRows) !== JSON.stringify(originalRows)
    if (!hasDraftChanges) {
      // 交接场景：无需原草稿，直接用工程库当前数据重新回写（服务端从库内读取，不改库内数据）
      resyncMutation.mutate()
      return
    }
    // 有本地草稿改动：先保存草稿再回写（保持既有语义，避免用库内旧数据覆盖草稿）
    saveMutation.mutate({ dryRun: false, rows: draftRows, writeBack: true })
  }

  // ---- 校验问题定位 ----
  const tableIssues = useMemo(
    () => (report?.issues ?? []).filter((issue) => issue.table === tableName),
    [report, tableName],
  )
  const cellIssues = useMemo(() => {
    const map = new Map<string, ValidationIssue[]>()
    for (const issue of tableIssues) {
      if (issue.row_index === null || !issue.field) continue
      const key = `${issue.row_index}|${issue.field}`
      map.set(key, [...(map.get(key) ?? []), issue])
    }
    return map
  }, [tableIssues])
  const rowIssues = useMemo(() => {
    const map = new Map<number, ValidationIssue[]>()
    for (const issue of tableIssues) {
      if (issue.row_index === null || issue.field) continue
      map.set(issue.row_index, [...(map.get(issue.row_index) ?? []), issue])
    }
    return map
  }, [tableIssues])

  const handleJumpToIssue = useCallback(
    (issue: ValidationIssue) => {
      if (issue.table && issue.table !== tableName) {
        setPendingJump(issue)
        switchTable(issue.table)
        return
      }
      setPendingJump(issue)
    },
    [tableName, switchTable],
  )

  useEffect(() => {
    const jump = pendingJump
    if (!jump || jump.table !== tableName) return
    if (jump.row_index === null) {
      setPendingJump(null)
      return
    }
    // 表结构尚未就绪（工坊刚挂载或切表，摘要 / 预览数据未到位）：等列就绪再定位，否则目标单元格尚未渲染，定位会丢失
    if (columns.length === 0 && (summaryQuery.isPending || (isDbTable && tableQuery.isPending))) return
    // 目标列在「精简核心列」下不渲染时，先切到「全部字段」再定位（否则单元格不存在，无法滚动与聚焦）
    if (jump.field && columnMode === 'core' && columns.length > 0) {
      const { visible } = resolveVisibleColumns(tableName, columns, columnMode)
      if (!visible.includes(jump.field)) {
        setColumnMode('all')
        return
      }
    }
    if (editMode) {
      setFilterText('')
      setSelectedRowIndex(jump.row_index)
      if (jump.field) setFocusedCell({ rowIndex: jump.row_index, field: jump.field })
      setPendingJump(null)
      return
    }
    const inPage = jump.row_index >= pageOffset && jump.row_index < pageOffset + PAGE_LIMIT
    if (inPage) {
      setFilterText('')
      setSelectedRowIndex(jump.row_index)
      if (jump.field) setFocusedCell({ rowIndex: jump.row_index, field: jump.field })
      setPendingJump(null)
      return
    }
    if (readTotalRows > FULL_LOAD_LIMIT) {
      pushToast(
        'info',
        `该表 ${readTotalRows} 行，超过 ${FULL_LOAD_LIMIT} 行上限，暂不支持自动定位；请用搜索筛选`,
      )
      setPendingJump(null)
      return
    }
    if (!loadingEditor) void enterEditMode()
  }, [
    pendingJump,
    tableName,
    columnMode,
    columns,
    isDbTable,
    summaryQuery.isPending,
    tableQuery.isPending,
    editMode,
    pageOffset,
    readTotalRows,
    loadingEditor,
    enterEditMode,
    pushToast,
  ])

  // P3.3：从 NO / DES 运行页门禁状态条一键跳回出错单元格（先切表定位，报告在门禁数据就绪后回填并钉住）
  const studioJump = useWorkspaceStore((s) => s.studioJump)
  const setStudioJump = useWorkspaceStore((s) => s.setStudioJump)
  const [gateReportArmed, setGateReportArmed] = useState(false)
  useEffect(() => {
    if (!studioJump) return
    if (studioJump.projectId !== projectId || studioJump.scenarioId !== scenarioId) return
    setStudioJump(null)
    handleJumpToIssue({
      table: studioJump.table,
      row_id: null,
      field: studioJump.field,
      severity: 'ERROR',
      code: studioJump.code,
      message: studioJump.message,
      hint: '',
      row_index: studioJump.rowIndex,
    })
    // 跳转瞬间 run-gate 可能仍在加载：先武装，待数据就绪后由下方 effect 回填
    setGateReportArmed(true)
  }, [studioJump, projectId, scenarioId, setStudioJump, handleJumpToIssue])

  useEffect(() => {
    if (!gateReportArmed) return
    const gateReport = runGateQuery.data?.report
    if (!gateReport) return
    gateReportPinnedRef.current = true
    setReport(gateReport)
    setGateReportArmed(false)
  }, [gateReportArmed, runGateQuery.data])

  // ---- 展示数据（筛选仅影响显示，保存仍提交全表）----
  const displayed = useMemo(() => {
    const source = editMode ? draftRows : readRows
    const baseIndex = editMode ? 0 : pageOffset
    const query = filterText.trim().toLowerCase()
    const rows: Array<Record<string, unknown>> = []
    const indices: number[] = []
    source.forEach((row, idx) => {
      const hit =
        !query ||
        Object.values(row).some(
          (value) =>
            value !== null && value !== undefined && String(value).toLowerCase().includes(query),
        )
      if (hit) {
        rows.push(row)
        indices.push(baseIndex + idx)
      }
    })
    return { rows, indices }
  }, [editMode, draftRows, readRows, pageOffset, filterText])

  const dirtyRowCount = useMemo(() => {
    if (!editMode) return 0
    let count = 0
    draftRows.forEach((row, idx) => {
      const orig = originalRows[idx]
      if (!orig) {
        count += 1
        return
      }
      const changed = Object.keys(row).some(
        (key) => String(row[key] ?? '') !== String(orig[key] ?? ''),
      )
      if (changed) count += 1
    })
    return count
  }, [editMode, draftRows, originalRows])

  const selectedRow = useMemo(() => {
    if (selectedRowIndex === null) return null
    if (editMode) return draftRows[selectedRowIndex] ?? null
    return readRows[selectedRowIndex - pageOffset] ?? null
  }, [selectedRowIndex, editMode, draftRows, readRows, pageOffset])

  const drawerTitle = useMemo(() => {
    if (!selectedRow) return '条件抽屉'
    const keys = tableMeta?.key_fields ?? []
    const keyText = keys
      .map((key) => String(selectedRow[key] ?? ''))
      .filter(Boolean)
      .join(' · ')
    return keyText || `第 ${(selectedRowIndex ?? 0) + 1} 行`
  }, [selectedRow, tableMeta, selectedRowIndex])

  const totalRows = editMode ? draftRows.length : readTotalRows
  const capabilityMeta = CAPABILITY_META[capability]
  const locallyEdited = summaryEntry?.locally_edited ?? false
  const breadcrumb = navItem
    ? viewMode === 'business'
      ? `${navItem.group.title} › ${navItem.item.label}`
      : `${navItem.group.title} › ${tableName}`
    : tableName

  return (
    <section className="surface-card overflow-hidden">
      <div className="flex items-stretch">
        <StudioObjectTree
          summary={summaryQuery.data}
          isLoading={summaryQuery.isLoading}
          selectedTable={tableName}
          onSelectTable={(next) => switchTable(next)}
          viewMode={viewMode}
          dirtyTableName={dirtyRowCount > 0 ? tableName : null}
        />

        <div className="flex min-w-0 flex-1 flex-col">
          {/* 工具栏 */}
          <div className="space-y-2 border-b border-[var(--border-subtle)] px-3 py-2">
            <div className="flex flex-wrap items-center gap-2 text-xs">
              <span className="truncate font-semibold">{breadcrumb}</span>
              <span title={capabilityMeta.desc} className="text-[11px] text-[var(--text-muted)]">
                {capabilityMeta.dot} {capabilityMeta.short}
              </span>
              {capability === 'compat' && viewMode === 'business' && (
                <span className="text-[10px] text-[var(--text-muted)]">
                  该表字段尚未纳入规范字段模型，业务视角暂显示规范英文列名（待二批迁入）
                </span>
              )}
              {isDbTable && (
                <span className="num text-[11px] text-[var(--text-muted)]">共 {totalRows} 行</span>
              )}
              {csvSyncPending ? (
                <span
                  title={csvSyncError ?? undefined}
                  className="rounded bg-[var(--danger-soft)] px-1.5 py-0.5 text-[10px] font-medium text-[var(--danger)]"
                >
                  CSV 回写失败 · 待同步
                </span>
              ) : locallyEdited ? (
                <span className="rounded bg-[var(--warning-soft)] px-1.5 py-0.5 text-[10px] font-medium text-[var(--warning)]">
                  待回写 CSV
                </span>
              ) : null}
              {dirtyRowCount > 0 && (
                <span className="rounded bg-[var(--accent-primary-soft)] px-1.5 py-0.5 text-[10px] font-medium text-[var(--accent-primary)]">
                  未保存 {dirtyRowCount} 行
                </span>
              )}

              <span className="ml-auto flex flex-wrap items-center gap-1.5">
                <div className="flex rounded-md bg-[var(--bg-surface-muted)] p-0.5 text-[11px]">
                  <button
                    type="button"
                    onClick={() => setViewMode('business')}
                    className={`rounded px-2 py-1 ${
                      viewMode === 'business'
                        ? 'bg-[var(--bg-surface)] font-medium text-[var(--text-primary)] shadow-xs'
                        : 'text-[var(--text-muted)]'
                    }`}
                  >
                    业务视角
                  </button>
                  <button
                    type="button"
                    onClick={() => setViewMode('engineering')}
                    className={`rounded px-2 py-1 ${
                      viewMode === 'engineering'
                        ? 'bg-[var(--bg-surface)] font-medium text-[var(--text-primary)] shadow-xs'
                        : 'text-[var(--text-muted)]'
                    }`}
                  >
                    工程视角
                  </button>
                </div>
                <div className="flex rounded-md bg-[var(--bg-surface-muted)] p-0.5 text-[11px]">
                  <button
                    type="button"
                    onClick={() => setColumnMode('core')}
                    className={`rounded px-2 py-1 ${
                      columnMode === 'core'
                        ? 'bg-[var(--bg-surface)] font-medium text-[var(--text-primary)] shadow-xs'
                        : 'text-[var(--text-muted)]'
                    }`}
                  >
                    精简核心列
                  </button>
                  <button
                    type="button"
                    onClick={() => setColumnMode('all')}
                    className={`rounded px-2 py-1 ${
                      columnMode === 'all'
                        ? 'bg-[var(--bg-surface)] font-medium text-[var(--text-primary)] shadow-xs'
                        : 'text-[var(--text-muted)]'
                    }`}
                  >
                    全部字段
                  </button>
                </div>
                <label className="flex items-center gap-1 rounded-md border border-[var(--border-subtle)] bg-[var(--bg-canvas)] px-2">
                  <Search className="h-3.5 w-3.5 text-[var(--text-muted)]" />
                  <input
                    type="text"
                    value={filterText}
                    onChange={(e) => setFilterText(e.target.value)}
                    placeholder="搜索 / 筛选"
                    className="h-7 w-28 bg-transparent text-[11px] outline-none"
                  />
                  {filterText && (
                    <button
                      type="button"
                      onClick={() => setFilterText('')}
                      className="text-[var(--text-muted)] hover:text-[var(--text-primary)]"
                    >
                      <X className="h-3 w-3" />
                    </button>
                  )}
                </label>
              </span>
            </div>

            {/* 子页签 */}
            {navItem?.item.subTabs && (
              <div className="flex flex-wrap items-center gap-1">
                {navItem.item.subTabs.map((tab) => (
                  <button
                    key={tab.tableName}
                    type="button"
                    onClick={() => switchTable(tab.tableName)}
                    className={`rounded-md px-2.5 py-1 text-[11px] transition-colors ${
                      tableName === tab.tableName
                        ? 'bg-[var(--accent-primary-soft)] font-medium text-[var(--accent-primary)]'
                        : 'text-[var(--text-muted)] hover:bg-[var(--bg-surface-muted)]'
                    }`}
                  >
                    {tab.label}
                  </button>
                ))}
              </div>
            )}

            {/* 独立库表提示：无案例 CSV 映射时的保存语义（由汇总/预览接口如实派生，不前端硬编码表名） */}
            {isDbTable && !hasCsvMapping && (
              <div className="text-[10px] text-[var(--text-muted)]">
                独立库表（无案例 CSV 映射）：留空字段按规范字段模型回填默认值；保存为整表替换，批内主键重复整批拒绝。
              </div>
            )}

            {/* 读态分页 / 进入编辑 */}
            {isDbTable && !editMode && (
              <div className="flex flex-wrap items-center gap-2 text-[11px] text-[var(--text-muted)]">
                <button
                  type="button"
                  disabled={pageOffset === 0}
                  onClick={() => setPageOffset((prev) => Math.max(0, prev - PAGE_LIMIT))}
                  className="rounded border border-[var(--border-subtle)] px-2 py-1 disabled:opacity-40"
                >
                  上一页
                </button>
                <span className="num">
                  {readTotalRows === 0
                    ? '0'
                    : `${pageOffset + 1}–${Math.min(pageOffset + PAGE_LIMIT, readTotalRows)}`}{' '}
                  / {readTotalRows}
                </span>
                <button
                  type="button"
                  disabled={pageOffset + PAGE_LIMIT >= readTotalRows}
                  onClick={() => setPageOffset((prev) => prev + PAGE_LIMIT)}
                  className="rounded border border-[var(--border-subtle)] px-2 py-1 disabled:opacity-40"
                >
                  下一页
                </button>
                <button
                  type="button"
                  disabled={loadingEditor}
                  onClick={() => void enterEditMode()}
                  className="ml-auto inline-flex items-center gap-1 rounded-md border border-[var(--accent-primary)] px-2.5 py-1 font-medium text-[var(--accent-primary)] hover:bg-[var(--accent-primary-soft)] disabled:opacity-50"
                >
                  <Pencil className="h-3.5 w-3.5" />
                  {loadingEditor ? '加载中...' : '开启在线编辑'}
                </button>
                {filterText && (
                  <span className="flex items-center gap-1 text-[var(--text-muted)]">
                    <Filter className="h-3 w-3" />
                    筛选仅影响显示
                  </span>
                )}
              </div>
            )}

            {/* 编辑工具条 */}
            {isDbTable && editMode && (
              <div className="flex flex-wrap items-center gap-2 text-[11px]">
                <button
                  type="button"
                  onClick={handleAddRow}
                  className="inline-flex items-center gap-1 rounded border border-[var(--border-subtle)] px-2 py-1 hover:bg-[var(--bg-surface-muted)]"
                >
                  <Plus className="h-3.5 w-3.5" />
                  新增行
                </button>
                <button
                  type="button"
                  onClick={() => setPasteOpen((v) => !v)}
                  className="inline-flex items-center gap-1 rounded border border-[var(--border-subtle)] px-2 py-1 hover:bg-[var(--bg-surface-muted)]"
                >
                  <ClipboardPaste className="h-3.5 w-3.5" />
                  Excel 粘贴导入
                </button>
                <button
                  type="button"
                  disabled={pastStack.length === 0}
                  onClick={handleUndo}
                  className="inline-flex items-center gap-1 rounded border border-[var(--border-subtle)] px-2 py-1 disabled:opacity-40"
                >
                  <Undo2 className="h-3.5 w-3.5" />
                  撤销
                </button>
                <button
                  type="button"
                  disabled={futureStack.length === 0}
                  onClick={handleRedo}
                  className="inline-flex items-center gap-1 rounded border border-[var(--border-subtle)] px-2 py-1 disabled:opacity-40"
                >
                  <Redo2 className="h-3.5 w-3.5" />
                  重做
                </button>
                <button
                  type="button"
                  disabled={dirtyRowCount === 0}
                  onClick={handleDiscardEdits}
                  className="inline-flex items-center gap-1 rounded border border-[var(--border-subtle)] px-2 py-1 disabled:opacity-40"
                >
                  <RotateCcw className="h-3.5 w-3.5" />
                  放弃改动
                </button>
                {hasCsvMapping ? (
                  <label
                    className="flex items-center gap-1 text-[var(--text-muted)]"
                    title={`勾选后将覆盖 cases/<case_id>/base/${csvFile}`}
                  >
                    <input
                      type="checkbox"
                      checked={writeBackCsv}
                      onChange={(e) => setWriteBackCsv(e.target.checked)}
                    />
                    <span>
                      {viewMode === 'engineering'
                        ? `同时回写案例 base/${csvFile}`
                        : '同时回写案例 CSV（目标文件见悬浮提示）'}
                    </span>
                  </label>
                ) : (
                  <span
                    className="text-[var(--text-muted)]"
                    title="该表为独立库表，没有案例 CSV 映射；保存只写工程库"
                  >
                    独立库表：无案例 CSV 映射，仅保存工程库
                  </span>
                )}
                <span className="ml-auto flex items-center gap-1.5">
                  <button
                    type="button"
                    disabled={saveMutation.isPending}
                    onClick={() => saveMutation.mutate({ dryRun: true })}
                    className="inline-flex items-center gap-1 rounded border border-[var(--accent-primary)] px-2.5 py-1 font-medium text-[var(--accent-primary)] hover:bg-[var(--accent-primary-soft)] disabled:opacity-50"
                  >
                    <ShieldCheck className="h-3.5 w-3.5" />
                    保存前体检
                  </button>
                  <button
                    type="button"
                    disabled={saveMutation.isPending}
                    onClick={() => saveMutation.mutate({ dryRun: false })}
                    className="inline-flex items-center gap-1 rounded bg-[var(--accent-primary)] px-2.5 py-1 font-medium text-[var(--text-on-accent)] disabled:opacity-50"
                  >
                    <Save className="h-3.5 w-3.5" />
                    {saveMutation.isPending ? '保存校验中...' : '保存入库'}
                  </button>
                  <button
                    type="button"
                    onClick={resetEditor}
                    className="rounded border border-[var(--border-subtle)] px-2 py-1 text-[var(--text-muted)] hover:bg-[var(--bg-surface-muted)]"
                  >
                    退出编辑
                  </button>
                </span>
              </div>
            )}

            {isDbTable && editMode && filterText && (
              <div className="flex items-center gap-1 text-[10px] text-[var(--text-muted)]">
                <Filter className="h-3 w-3" />
                筛选仅影响显示，保存仍提交全表（{draftRows.length} 行）
              </div>
            )}
          </div>

          {/* Excel 粘贴导入面板 */}
          {pasteOpen && editMode && (
            <div className="space-y-2 border-b border-[var(--border-subtle)] bg-[var(--bg-surface-muted)] px-3 py-2">
              <div className="flex flex-wrap items-center gap-3 text-[11px]">
                <span className="font-semibold">Excel 粘贴导入</span>
                <label className="flex items-center gap-1">
                  <input
                    type="radio"
                    name="pasteMode"
                    checked={pasteMode === 'append'}
                    onChange={() => setPasteMode('append')}
                  />
                  追加到末尾
                </label>
                <label className="flex items-center gap-1">
                  <input
                    type="radio"
                    name="pasteMode"
                    checked={pasteMode === 'replace'}
                    onChange={() => setPasteMode('replace')}
                  />
                  替换全部行
                </label>
                <span className="text-[var(--text-muted)]">
                  缺少的列按列名对齐；未识别列将被忽略
                </span>
              </div>
              <textarea
                rows={5}
                value={pasteText}
                onChange={(e) => setPasteText(e.target.value)}
                placeholder={`支持直接粘贴 Excel 复制内容，列名：${columns.slice(0, 6).join(' / ')}...`}
                className="mono w-full rounded border border-[var(--border-subtle)] bg-[var(--bg-canvas)] p-2 text-[11px] outline-none focus:border-[var(--accent-primary)]"
              />
              <div className="flex items-center gap-2">
                <button
                  type="button"
                  onClick={handleApplyPasteImport}
                  className="rounded bg-[var(--accent-primary)] px-3 py-1 text-[11px] font-medium text-[var(--text-on-accent)]"
                >
                  解析并写入草稿
                </button>
                <button
                  type="button"
                  onClick={() => setPasteOpen(false)}
                  className="rounded border border-[var(--border-subtle)] px-3 py-1 text-[11px]"
                >
                  取消
                </button>
              </div>
            </div>
          )}

          {/* 主区：网格 / 待入库与规划说明 / 空态 */}
          <div className="min-h-[240px] flex-1">
            {!summaryReady ? (
              <div className="px-6 py-8 text-[12px] text-[var(--text-muted)]">
                {summaryQuery.isError
                  ? '读取业务对象汇总失败，请检查工程与情景是否可用'
                  : '读取业务对象汇总中...'}
              </div>
            ) : !isDbTable ? (
              <StudioPendingPanel
                tableName={tableName}
                label={navItem?.item.label ?? tableName}
                capability={capability}
                entry={summaryEntry}
                viewMode={viewMode}
              />
            ) : tableQuery.isLoading ? (
              <div className="px-6 py-8 text-[12px] text-[var(--text-muted)]">加载表数据中...</div>
            ) : displayed.rows.length === 0 ? (
              <div className="px-6 py-8 text-[12px] text-[var(--text-muted)]">
                {filterText
                  ? '当前筛选条件下无匹配行'
                  : editMode
                    ? '草稿为空，可点击「新增行」或「Excel 粘贴导入」'
                    : '该表暂无数据'}
              </div>
            ) : (
              <StudioDataGrid
                tableName={tableName}
                columns={columns}
                schema={columnSchema}
                tableMeta={tableMeta}
                rows={displayed.rows}
                rowIndices={displayed.indices}
                originalRows={editMode ? originalRows : undefined}
                editMode={editMode}
                viewMode={viewMode}
                columnMode={columnMode}
                referenceItems={referenceItems}
                referenceOptions={referenceOptions}
                cellIssues={cellIssues}
                rowIssues={rowIssues}
                focusedCell={focusedCell}
                selectedRowIndex={selectedRowIndex}
                onCellChange={handleCellChange}
                onCopyRow={handleCopyRow}
                onDeleteRow={handleDeleteRow}
                onSelectRow={(rowIndex) => {
                  setSelectedRowIndex(rowIndex)
                  setDrawerOpen(true)
                }}
                onPasteBlock={handlePasteBlock}
              />
            )}
          </div>
        </div>

        <StudioInspectorDrawer
          open={drawerOpen && isDbTable && selectedRow !== null}
          onClose={() => setDrawerOpen(false)}
          title={drawerTitle}
          subtitle={viewMode === 'engineering' ? tableName : undefined}
          capability={capability}
          tableName={tableName}
          row={selectedRow}
          schemaByName={schemaByName}
          tableMeta={tableMeta}
          referenceItems={referenceItems}
          viewMode={viewMode}
          editable={editMode}
          workdaysPerWeek={summaryQuery.data?.topology.workdays_per_week ?? 5}
          crossData={crossQuery.data ?? null}
          onChangeField={(field, next) => {
            if (selectedRowIndex !== null) handleCellChange(selectedRowIndex, field, next)
          }}
          onJumpToTable={(next, nextFilter) => switchTable(next, nextFilter)}
        />
      </div>

      <StudioValidationBar
        editMode={editMode}
        dirtyRowCount={dirtyRowCount}
        totalRows={totalRows}
        locallyEdited={locallyEdited}
        csvSyncPending={csvSyncPending}
        csvSyncError={csvSyncError}
        csvSyncAttempts={csvSyncAttempts}
        csvSyncLastAttemptAt={csvSyncLastAttemptAt}
        hasDraftChanges={dirtyRowCount > 0}
        retrying={saveMutation.isPending || resyncMutation.isPending}
        canRetry={isDbTable && hasCsvMapping}
        report={report}
        currentTable={tableName}
        viewMode={viewMode}
        fieldLabels={fieldLabels}
        tableLabels={TABLE_LABELS}
        onJumpToIssue={handleJumpToIssue}
        onRetryCsvSync={() => void handleRetryCsvSync()}
        runGate={runGateQuery.data ?? null}
        confirming={confirmMutation.isPending}
        onConfirmInputs={() => confirmMutation.mutate()}
      />
    </section>
  )
}
