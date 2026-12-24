import { create } from 'zustand'
import type {
  CompareMode,
  CompareScope,
  CompareViewStyle,
  CurrencyUnit,
  NavSection,
} from '../api/types'

export interface ToastItem {
  id: string
  tone: 'info' | 'success' | 'error'
  message: string
}

interface WorkspaceState {
  theme: 'light' | 'dark'
  sidebarCollapsed: boolean
  activeNav: NavSection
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
  toasts: ToastItem[]

  toggleTheme: () => void
  toggleSidebar: () => void
  setSidebarCollapsed: (collapsed: boolean) => void
  setActiveNav: (nav: NavSection) => void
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
  pushToast: (tone, message) => {
    const id = `${Date.now()}_${Math.random().toString(36).slice(2, 7)}`
    set((s) => ({ toasts: [...s.toasts.slice(-3), { id, tone, message }] }))
    setTimeout(() => {
      set((s) => ({ toasts: s.toasts.filter((t) => t.id !== id) }))
    }, 4500)
  },
  dismissToast: (id) => set((s) => ({ toasts: s.toasts.filter((t) => t.id !== id) })),
}))
