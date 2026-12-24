import {
  Activity,
  BarChart3,
  BookOpen,
  CalendarRange,
  ChevronLeft,
  ChevronRight,
  Cpu,
  Database,
  Download,
  Factory,
  FileSpreadsheet,
  FolderPlus,
  GitCompareArrows,
  Layers,
  MapPin,
  Moon,
  Radar,
  RefreshCw,
  ShieldAlert,
  Sun,
  Trash2,
  Truck,
} from 'lucide-react'
import { useEffect, useRef, useState, type ReactNode } from 'react'
import { apiClient } from '../api/client'
import type { AsyncJob, NavSection, ProjectItem, RunSnapshotSummary } from '../api/types'
import { useWorkspaceStore } from '../store/workspaceStore'

interface AppShellProps {
  projects: ProjectItem[]
  runs: RunSnapshotSummary[]
  jobs: AsyncJob[]
  isSyncing: boolean
  onSync: () => void
  onUnloadProject?: (projectId: string) => Promise<void> | void
  children: ReactNode
}

type NavItem = { id: NavSection; label: string; icon: typeof Layers; badge?: string }

/**
 * 一级侧栏分区（保留全部 11 个页面，仅按动线分组并上移数据工坊）：
 * 概览与数据 → 规划与仿真实验 → 多维结果分析 → 联调、孪生与治理。
 */
const NAV_GROUPS: Array<{ title: string; items: NavItem[] }> = [
  {
    title: '概览与数据',
    items: [
      { id: 'overview', label: '总览与方案对比', icon: Layers },
      { id: 'studio', label: '模型数据与校准', icon: Database },
    ],
  },
  {
    title: '规划与仿真实验',
    items: [
      { id: 'sop', label: '18月 S&OP 匹配', icon: CalendarRange, badge: 'S&OP' },
      { id: 'des', label: '自主 DES 仿真', icon: Activity, badge: 'DES' },
      { id: 'network', label: 'GIS 网络与服务区', icon: MapPin },
    ],
  },
  {
    title: '多维结果分析',
    items: [
      { id: 'financials', label: '财务 P&L 与对账', icon: BarChart3 },
      { id: 'operations', label: '库存、运输与碳排', icon: Truck },
      { id: 'shopfloor', label: '车间瓶颈与四段归因', icon: Factory },
    ],
  },
  {
    title: '联调、孪生与治理',
    items: [
      { id: 'simio', label: 'Simio L2 联调', icon: Cpu, badge: 'L2' },
      { id: 'twin', label: '运营数字孪生', icon: Radar, badge: 'Twin' },
      { id: 'governance', label: 'AI 诊断与门控', icon: ShieldAlert, badge: 'Gate' },
    ],
  },
]

export function AppShell({
  projects,
  runs,
  jobs,
  isSyncing,
  onSync,
  onUnloadProject,
  children,
}: AppShellProps) {
  const [confirmUnload, setConfirmUnload] = useState(false)
  const [unloading, setUnloading] = useState(false)
  const {
    theme,
    toggleTheme,
    sidebarCollapsed,
    toggleSidebar,
    setSidebarCollapsed,
    activeNav,
    setActiveNav,
    projectId,
    setProjectId,
    benchmarkRunId,
    selectedRunIds,
    compareMode,
    compareScope,
    currency,
    setCurrency,
    setBasketOpen,
    setJobsOpen,
    setExampleModalOpen,
    setCreateProjectModalOpen,
    setExcelImportModalOpen,
    pushToast,
  } = useWorkspaceStore()

  useEffect(() => {
    setConfirmUnload(false)
  }, [projectId])

  // 进入「模型数据与校准」三栏工作台时自动收起一级侧栏为 64px 图标条，离开时恢复展开
  const autoCollapsedRef = useRef(false)
  const prevNavRef = useRef<NavSection>(activeNav)
  useEffect(() => {
    const prev = prevNavRef.current
    if (prev === activeNav) return
    prevNavRef.current = activeNav
    if (activeNav === 'studio' && !useWorkspaceStore.getState().sidebarCollapsed) {
      autoCollapsedRef.current = true
      setSidebarCollapsed(true)
    } else if (prev === 'studio' && autoCollapsedRef.current) {
      autoCollapsedRef.current = false
      setSidebarCollapsed(false)
    }
  }, [activeNav, setSidebarCollapsed])

  const activeJobsCount = jobs.filter((j) => j.status === 'QUEUED' || j.status === 'RUNNING').length
  const benchRun = runs.find((r) => r.run_id === benchmarkRunId)

  const handleExport = async (fmt: 'html' | 'xlsx') => {
    if (selectedRunIds.length === 0) {
      pushToast('error', '请先在对比篮选择至少 1 个运行快照')
      return
    }
    try {
      await apiClient.downloadReport({
        run_ids: selectedRunIds,
        benchmark_run_id: benchmarkRunId,
        mode: compareMode,
        scope: compareScope,
        currency,
        fmt,
      })
      pushToast('success', fmt === 'html' ? '已打开可打印 HTML 对比简报' : '已生成 Excel 对比核对包')
    } catch (err) {
      pushToast('error', err instanceof Error ? err.message : '报告导出失败')
    }
  }

  return (
    <div className="flex h-screen w-screen overflow-hidden bg-[var(--bg-canvas)] text-[var(--text-primary)]">
      {/* 左侧导航栏 */}
      <aside
        className={`flex shrink-0 flex-col border-r border-[var(--border-subtle)] bg-[var(--bg-surface)] transition-all duration-200 ${
          sidebarCollapsed ? 'w-16' : 'w-[228px]'
        }`}
      >
        <div className="flex h-14 items-center justify-between border-b border-[var(--border-subtle)] px-3.5">
          {!sidebarCollapsed && (
            <div className="flex items-center gap-2.5 overflow-hidden">
              <div className="flex h-7 w-7 shrink-0 items-center justify-center rounded-md bg-[var(--accent-primary)] text-xs font-bold text-white">
                A
              </div>
              <div className="truncate">
                <div className="text-sm font-semibold leading-tight tracking-tight">Anylo</div>
                <div className="text-[10px] text-[var(--text-muted)]">跨层仿真工作台</div>
              </div>
            </div>
          )}
          <button
            type="button"
            onClick={() => {
              autoCollapsedRef.current = false
              toggleSidebar()
            }}
            title={sidebarCollapsed ? '展开导航' : '收起导航'}
            className="flex h-7 w-7 items-center justify-center rounded-md text-[var(--text-muted)] hover:bg-[var(--bg-surface-muted)] hover:text-[var(--text-primary)]"
          >
            {sidebarCollapsed ? <ChevronRight className="h-4 w-4" /> : <ChevronLeft className="h-4 w-4" />}
          </button>
        </div>

        <nav className="flex-1 space-y-2 overflow-y-auto p-2.5">
          {NAV_GROUPS.map((group, groupIdx) => (
            <div key={group.title} className="space-y-1">
              {sidebarCollapsed ? (
                groupIdx > 0 && (
                  <div className="mx-2 border-t border-[var(--border-subtle)]" aria-hidden />
                )
              ) : (
                <div className="px-2.5 pt-1 text-[10px] font-semibold tracking-wide text-[var(--text-muted)]">
                  {group.title}
                </div>
              )}
              {group.items.map((item) => {
                const Icon = item.icon
                const active = activeNav === item.id
                return (
                  <button
                    key={item.id}
                    type="button"
                    onClick={() => setActiveNav(item.id)}
                    title={item.label}
                    className={`flex w-full items-center justify-between rounded-lg px-2.5 py-2 text-left text-[13px] font-medium transition-colors ${
                      active
                        ? 'bg-[var(--accent-primary-soft)] text-[var(--accent-primary)]'
                        : 'text-[var(--text-secondary)] hover:bg-[var(--bg-surface-muted)] hover:text-[var(--text-primary)]'
                    }`}
                  >
                    <span className="flex items-center gap-2.5 truncate">
                      <Icon className="h-4 w-4 shrink-0" />
                      {!sidebarCollapsed && <span className="truncate">{item.label}</span>}
                    </span>
                    {!sidebarCollapsed && item.badge && (
                      <span className="rounded bg-[var(--bg-surface-muted)] px-1.5 py-0.5 text-[10px] font-medium text-[var(--text-muted)]">
                        {item.badge}
                      </span>
                    )}
                  </button>
                )
              })}
            </div>
          ))}
        </nav>

        {!sidebarCollapsed && (
          <div className="border-t border-[var(--border-subtle)] p-3 text-[11px] text-[var(--text-muted)]">
            <div className="flex items-center justify-between">
              <span>计算口径</span>
              <span className="font-medium text-[var(--text-secondary)]">后端真相源</span>
            </div>
            <div className="mt-1 flex items-center justify-between">
              <span>当前工程运行</span>
              <span className="num font-medium text-[var(--text-secondary)]">{runs.length} 条</span>
            </div>
          </div>
        )}
      </aside>

      {/* 右侧主区 */}
      <div className="flex min-w-0 flex-1 flex-col">
        {/* 顶部全局上下文栏 */}
        <header className="flex h-14 shrink-0 items-center justify-between gap-3 border-b border-[var(--border-subtle)] bg-[var(--bg-header)] px-5 backdrop-blur">
          <div className="flex min-w-0 items-center gap-3">
            {/* 工程选择 */}
            <div className="flex items-center gap-1.5">
              <span className="text-xs text-[var(--text-muted)]">工程</span>
              <select
                value={projectId ?? ''}
                onChange={(e) => setProjectId(e.target.value || null)}
                aria-label="选择工程"
                className="h-8 rounded-md border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-2.5 text-xs font-medium text-[var(--text-primary)] outline-none focus:border-[var(--accent-primary)]"
              >
                {projects.length === 0 && <option value="">暂无工程</option>}
                {projects.map((p) => (
                  <option key={p.project_id} value={p.project_id}>
                    {p.project_id} ({p.scenario_count}场景 · {p.run_count}运行)
                  </option>
                ))}
              </select>
              <button
                type="button"
                onClick={() => setCreateProjectModalOpen(true)}
                title="按行业结构模板或空白结构新建工程"
                className="inline-flex h-8 items-center gap-1 rounded-md bg-[var(--accent-primary)] px-2.5 text-xs font-medium text-white hover:opacity-90"
              >
                <FolderPlus className="h-3.5 w-3.5" />
                新建
              </button>
              <button
                type="button"
                onClick={() => setExcelImportModalOpen(true)}
                title="下载标准多表 Excel 模板或上传校验建库"
                className="inline-flex h-8 items-center gap-1 rounded-md border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-2.5 text-xs font-medium text-[var(--text-secondary)] hover:border-[var(--accent-primary)] hover:text-[var(--text-primary)]"
              >
                <FileSpreadsheet className="h-3.5 w-3.5 text-[var(--accent-primary)]" />
                Excel 建库
              </button>
              <button
                type="button"
                onClick={onSync}
                disabled={isSyncing}
                title="扫描工作区并同步入库"
                className="inline-flex h-8 items-center gap-1 rounded-md border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-2.5 text-xs font-medium text-[var(--text-secondary)] hover:bg-[var(--bg-surface-muted)] disabled:opacity-50"
              >
                <RefreshCw className={`h-3.5 w-3.5 ${isSyncing ? 'animate-spin' : ''}`} />
                同步
              </button>
              <button
                type="button"
                onClick={() => setExampleModalOpen(true)}
                title="按需载入内置示例工程"
                className="inline-flex h-8 items-center gap-1 rounded-md border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-2.5 text-xs font-medium text-[var(--text-secondary)] hover:bg-[var(--bg-surface-muted)]"
              >
                <BookOpen className="h-3.5 w-3.5" />
                示例库
              </button>
              {projectId && onUnloadProject && (
                confirmUnload ? (
                  <div className="inline-flex items-center gap-1">
                    <button
                      type="button"
                      disabled={unloading}
                      onClick={async () => {
                        setUnloading(true)
                        try {
                          await onUnloadProject(projectId)
                          setConfirmUnload(false)
                        } finally {
                          setUnloading(false)
                        }
                      }}
                      title="仅从工作台移出工程数据，不删除示例源文件"
                      className="inline-flex h-8 items-center gap-1 rounded-md border border-rose-500/50 bg-rose-500/10 px-2 text-xs font-medium text-rose-600 hover:bg-rose-500/20 disabled:opacity-50"
                    >
                      {unloading ? '移出中...' : '确认移出'}
                    </button>
                    <button
                      type="button"
                      onClick={() => setConfirmUnload(false)}
                      className="inline-flex h-8 items-center rounded-md border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-2 text-xs text-[var(--text-muted)] hover:bg-[var(--bg-surface-muted)]"
                    >
                      取消
                    </button>
                  </div>
                ) : (
                  <button
                    type="button"
                    onClick={() => setConfirmUnload(true)}
                    title="从工作台移出当前工程（保留示例库源文件）"
                    className="inline-flex h-8 items-center gap-1 rounded-md border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-2 text-xs font-medium text-[var(--text-muted)] hover:border-rose-500/40 hover:text-rose-600"
                  >
                    <Trash2 className="h-3.5 w-3.5" />
                    移出
                  </button>
                )
              )}
            </div>

            <div className="h-4 w-px bg-[var(--border-subtle)]" />

            {/* Benchmark + 对比篮入口 */}
            <button
              type="button"
              onClick={() => setBasketOpen(true)}
              className="inline-flex h-8 items-center gap-2 rounded-md border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-3 text-xs font-medium hover:border-[var(--accent-primary)]"
            >
              <GitCompareArrows className="h-3.5 w-3.5 text-[var(--accent-primary)]" />
              <span className="text-[var(--text-muted)]">基准:</span>
              <span className="max-w-[140px] truncate text-[var(--text-primary)]">
                {benchRun ? benchRun.scenario_id : '未选择'}
              </span>
              <span className="num rounded-full bg-[var(--accent-primary-soft)] px-2 py-0.5 text-[11px] font-semibold text-[var(--accent-primary)]">
                对比篮 {selectedRunIds.length}/{runs.length}
              </span>
            </button>
          </div>

          {/* 右侧工具条 */}
          <div className="flex items-center gap-2">
            {/* 币种口径切换 */}
            <div className="inline-flex rounded-md border border-[var(--border-subtle)] bg-[var(--bg-surface-muted)] p-0.5 text-xs">
              {(['USD', 'CNY'] as const).map((ccy) => (
                <button
                  key={ccy}
                  type="button"
                  onClick={() => setCurrency(ccy)}
                  className={`rounded px-2.5 py-1 font-medium transition-colors ${
                    currency === ccy
                      ? 'bg-[var(--bg-surface)] text-[var(--text-primary)] shadow-xs'
                      : 'text-[var(--text-muted)] hover:text-[var(--text-primary)]'
                  }`}
                >
                  {ccy}
                </button>
              ))}
            </div>

            <button
              type="button"
              onClick={() => handleExport('html')}
              title="打开可打印 HTML 对比简报"
              className="inline-flex h-8 items-center gap-1.5 rounded-md border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-2.5 text-xs font-medium text-[var(--text-secondary)] hover:bg-[var(--bg-surface-muted)]"
            >
              <Download className="h-3.5 w-3.5" />
              简报
            </button>
            <button
              type="button"
              onClick={() => handleExport('xlsx')}
              title="导出多 Sheet Excel 核对包"
              className="inline-flex h-8 items-center gap-1.5 rounded-md border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-2.5 text-xs font-medium text-[var(--text-secondary)] hover:bg-[var(--bg-surface-muted)]"
            >
              <FileSpreadsheet className="h-3.5 w-3.5" />
              Excel
            </button>

            <button
              type="button"
              onClick={() => setJobsOpen(true)}
              className="relative inline-flex h-8 items-center gap-1.5 rounded-md border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-2.5 text-xs font-medium text-[var(--text-secondary)] hover:bg-[var(--bg-surface-muted)]"
            >
              <Activity className={`h-3.5 w-3.5 ${activeJobsCount > 0 ? 'text-[var(--accent-primary)]' : ''}`} />
              <span>任务</span>
              {activeJobsCount > 0 && (
                <span className="num flex h-4 min-w-4 items-center justify-center rounded-full bg-[var(--accent-primary)] px-1 text-[10px] font-semibold text-white">
                  {activeJobsCount}
                </span>
              )}
            </button>

            <button
              type="button"
              onClick={toggleTheme}
              title={theme === 'light' ? '切换 Deep Slate 深色主题' : '切换 Precision Light 浅色主题'}
              className="flex h-8 w-8 items-center justify-center rounded-md border border-[var(--border-subtle)] bg-[var(--bg-surface)] text-[var(--text-secondary)] hover:bg-[var(--bg-surface-muted)]"
            >
              {theme === 'light' ? <Moon className="h-4 w-4" /> : <Sun className="h-4 w-4" />}
            </button>
          </div>
        </header>

        {/* 主视图滚动画布 */}
        <main className="min-h-0 flex-1 overflow-y-auto p-5">{children}</main>
      </div>
    </div>
  )
}
