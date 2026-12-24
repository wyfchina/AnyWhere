import { create } from 'zustand'
import type {
  CompareMode,
  CompareScope,
  CompareViewStyle,
  CurrencyUnit,
  NavSection,
  OverviewTab,
} from '../api/types'

export interface ToastItem {
  id: string
  tone: 'info' | 'success' | 'error'
  message: string
}

/** P3.3：从运行页一键跳回数据工坊的定位目标（表 + 行 + 单元格）。 */
export interface StudioJumpTarget {
  projectId: string
  scenarioId: string
  table: string
  rowIndex: number | null
  field: string | null
  message: string
  code: string
}

interface WorkspaceState {
  theme: 'light' | 'dark'
  sidebarCollapsed: boolean
  activeNav: NavSection
  overviewTab: OverviewTab
  projectId: string | null
  benchmarkRunId: string | null
  selectedRunIds: string[]
  compareMode: CompareMode
  compareScope: CompareScope
  compareViewStyle: CompareViewStyle
  currency: CurrencyUnit
  basketOpen: boolean
  jobsOpen: boolean
  deriveModalOpen: boolean
  exampleModalOpen: boolean
  createProjectModalOpen: boolean
  excelImportModalOpen: boolean
  importAlxTarget: { projectId: string; scenarioId: string } | null
  /** P3.3：待消费的数据工坊定位目标（由运行页门禁状态条写入） */
  studioJump: StudioJumpTarget | null
  toasts: ToastItem[]

  toggleTheme: () => void
  toggleSidebar: () => void
  setSidebarCollapsed: (collapsed: boolean) => void
  setActiveNav: (nav: NavSection) => void
  setOverviewTab: (tab: OverviewTab) => void
  setProjectId: (pid: string | null) => void
  setBenchmarkRunId: (rid: string | null) => void
  setSelectedRunIds: (rids: string[]) => void
  toggleRunInBasket: (rid: string) => void
  setCompareMode: (mode: CompareMode) => void
  setCompareScope: (scope: CompareScope) => void
  setCompareViewStyle: (style: CompareViewStyle) => void
  setCurrency: (ccy: CurrencyUnit) => void
  setBasketOpen: (open: boolean) => void
  setJobsOpen: (open: boolean) => void
  setDeriveModalOpen: (open: boolean) => void
  setExampleModalOpen: (open: boolean) => void
  setCreateProjectModalOpen: (open: boolean) => void
  setExcelImportModalOpen: (open: boolean) => void
  setImportAlxTarget: (target: { projectId: string; scenarioId: string } | null) => void
  setStudioJump: (target: StudioJumpTarget | null) => void
  /** 切换到数据工坊并定位到指定表 / 行 / 单元格 */
  jumpToStudio: (target: StudioJumpTarget) => void
  pushToast: (tone: ToastItem['tone'], message: string) => void
  dismissToast: (id: string) => void
}

const getInitialTheme = (): 'light' | 'dark' => {
  try {
    return localStorage.getItem('anylo-ui-theme') === 'dark' ? 'dark' : 'light'
  } catch {
    return 'light'
  }
}

export const useWorkspaceStore = create<WorkspaceState>((set) => ({
  theme: getInitialTheme(),
  sidebarCollapsed: false,
  activeNav: 'overview',
  overviewTab: 'summary',
  projectId: null,
  benchmarkRunId: null,
  selectedRunIds: [],
  compareMode: 'union',
  compareScope: 'all',
  compareViewStyle: 'auto',
  currency: 'USD',
  basketOpen: false,
  jobsOpen: false,
  deriveModalOpen: false,
  exampleModalOpen: false,
  createProjectModalOpen: false,
  excelImportModalOpen: false,
  importAlxTarget: null,
  studioJump: null,
  toasts: [],

  toggleTheme: () =>
    set((s) => {
      const next = s.theme === 'light' ? 'dark' : 'light'
      try {
        localStorage.setItem('anylo-ui-theme', next)
      } catch {
        // ignore storage errors
      }
      if (next === 'dark') {
        document.documentElement.setAttribute('data-theme', 'dark')
      } else {
        document.documentElement.removeAttribute('data-theme')
      }
      return { theme: next }
    }),

  toggleSidebar: () => set((s) => ({ sidebarCollapsed: !s.sidebarCollapsed })),
  setSidebarCollapsed: (sidebarCollapsed) => set({ sidebarCollapsed }),
  setActiveNav: (activeNav) => set({ activeNav }),
  setOverviewTab: (overviewTab) => set({ overviewTab }),
  setProjectId: (projectId) => set({ projectId, benchmarkRunId: null, selectedRunIds: [] }),
  setBenchmarkRunId: (benchmarkRunId) =>
    set((s) => {
      if (!benchmarkRunId) return { benchmarkRunId: null }
      const nextSelected = s.selectedRunIds.includes(benchmarkRunId)
        ? s.selectedRunIds
        : [benchmarkRunId, ...s.selectedRunIds]
      return { benchmarkRunId, selectedRunIds: nextSelected }
    }),
  setSelectedRunIds: (selectedRunIds) => set({ selectedRunIds }),
  toggleRunInBasket: (rid) =>
    set((s) => {
      const exists = s.selectedRunIds.includes(rid)
      if (exists && s.selectedRunIds.length <= 1) return s
      const next = exists
        ? s.selectedRunIds.filter((x) => x !== rid)
        : [...s.selectedRunIds, rid]
      const nextBench =
        s.benchmarkRunId && next.includes(s.benchmarkRunId) ? s.benchmarkRunId : next[0] ?? null
      return { selectedRunIds: next, benchmarkRunId: nextBench }
    }),
  setCompareMode: (compareMode) => set({ compareMode }),
  setCompareScope: (compareScope) => set({ compareScope }),
  setCompareViewStyle: (compareViewStyle) => set({ compareViewStyle }),
  setCurrency: (currency) => set({ currency }),
  setBasketOpen: (basketOpen) => set({ basketOpen }),
  setJobsOpen: (jobsOpen) => set({ jobsOpen }),
  setDeriveModalOpen: (deriveModalOpen) => set({ deriveModalOpen }),
  setExampleModalOpen: (exampleModalOpen) => set({ exampleModalOpen }),
  setCreateProjectModalOpen: (createProjectModalOpen) => set({ createProjectModalOpen }),
  setExcelImportModalOpen: (excelImportModalOpen) => set({ excelImportModalOpen }),
  setImportAlxTarget: (importAlxTarget) => set({ importAlxTarget }),
  setStudioJump: (studioJump) => set({ studioJump }),
  jumpToStudio: (studioJump) => set({ studioJump, activeNav: 'studio' }),
  pushToast: (tone, message) => {
    const id = `${Date.now()}_${Math.random().toString(36).slice(2, 7)}`
    set((s) => ({ toasts: [...s.toasts.slice(-3), { id, tone, message }] }))
    setTimeout(() => {
      set((s) => ({ toasts: s.toasts.filter((t) => t.id !== id) }))
    }, 4500)
  },
  dismissToast: (id) => set((s) => ({ toasts: s.toasts.filter((t) => t.id !== id) })),
}))
