import { useQuery, useQueryClient } from '@tanstack/react-query'
import { CheckCircle2, Info, X, XCircle } from 'lucide-react'
import { useEffect, useRef } from 'react'
import { apiClient } from './api/client'
import { AppShell } from './components/AppShell'
import { CreateProjectModal } from './components/CreateProjectModal'
import { DeriveScenarioModal } from './components/DeriveScenarioModal'
import { ExampleLibraryModal } from './components/ExampleLibraryModal'
import { ImportAlxModal } from './components/ImportAlxModal'
import { ImportExcelProjectModal } from './components/ImportExcelProjectModal'
import { JobsDrawer } from './components/JobsDrawer'
import { RunBasketDrawer } from './components/RunBasketDrawer'
import { WorkspaceWelcomePanel } from './components/WorkspaceWelcomePanel'
import { DataStudioPage } from './pages/DataStudioPage'
import { DesWorkbenchPage } from './pages/DesWorkbenchPage'
import { DigitalTwinPage } from './pages/DigitalTwinPage'
import { FinancialsPage } from './pages/FinancialsPage'
import { GovernancePage } from './pages/GovernancePage'
import { NetworkGisPage } from './pages/NetworkGisPage'
import { OperationsCarbonPage } from './pages/OperationsCarbonPage'
import { OverviewPage } from './pages/OverviewPage'
import { ShopfloorTracePage } from './pages/ShopfloorTracePage'
import { SimioLabPage } from './pages/SimioLabPage'
import { SopWorkbenchPage } from './pages/SopWorkbenchPage'
import { useWorkspaceStore } from './store/workspaceStore'

export function App() {
  const qc = useQueryClient()
  const {
    activeNav,
    setActiveNav,
    projectId,
    setProjectId,
    benchmarkRunId,
    setBenchmarkRunId,
    selectedRunIds,
    setSelectedRunIds,
    compareMode,
    compareScope,
    currency,
    toasts,
    dismissToast,
    pushToast,
  } = useWorkspaceStore()

  const projectsQuery = useQuery({
    queryKey: ['projects'],
    queryFn: apiClient.listProjects,
  })
  const projects = projectsQuery.data?.projects ?? []

  // 工程列表变动时同步当前选中工程（空工作区置空，有效工程则优先选中）
  useEffect(() => {
    if (projectsQuery.isLoading) return
    if (projects.length === 0) {
      if (projectId !== null) {
        setProjectId(null)
      }
      return
    }
    const exists = projectId && projects.some((p) => p.project_id === projectId)
    if (!exists) {
      setProjectId(projects[0].project_id)
    }
  }, [projectsQuery.isLoading, projectId, projects, setProjectId])

  const currentProject = projects.find((p) => p.project_id === projectId)

  const scenariosQuery = useQuery({
    queryKey: ['scenarios', projectId],
    queryFn: () => apiClient.listScenarios(projectId!),
    enabled: Boolean(projectId),
  })
  const scenarios = scenariosQuery.data?.scenarios ?? []

  const runsQuery = useQuery({
    queryKey: ['runs', projectId],
    queryFn: () => apiClient.listRuns(projectId ?? undefined),
    enabled: Boolean(projectId),
  })
  const runs = runsQuery.data?.runs ?? []

  // 初始对比篮自动填充当前工程全部可用运行，并优先将根场景（parent_scenario_id 为空）对应运行设为基准
  useEffect(() => {
    if (runs.length === 0) return
    const validIds = new Set(runs.map((r) => r.run_id))
    const currentValid = selectedRunIds.filter((id) => validIds.has(id))
    if (currentValid.length === 0) {
      const rootScenIds = new Set(
        scenarios.filter((s) => !s.parent_scenario_id).map((s) => s.scenario_id),
      )
      const rootRun = runs.find((r) => rootScenIds.has(r.scenario_id))
      const ordered = rootRun
        ? [rootRun.run_id, ...runs.filter((r) => r.run_id !== rootRun.run_id).map((r) => r.run_id)]
        : runs.map((r) => r.run_id)
      setSelectedRunIds(ordered)
      setBenchmarkRunId(ordered[0])
    } else if (!benchmarkRunId || !validIds.has(benchmarkRunId)) {
      setBenchmarkRunId(currentValid[0])
    }
  }, [runs, scenarios, selectedRunIds, benchmarkRunId, setSelectedRunIds, setBenchmarkRunId])

  const compareQuery = useQuery({
    queryKey: ['compare', selectedRunIds, benchmarkRunId, compareMode, compareScope, currency],
    queryFn: () =>
      apiClient.compareRuns({
        run_ids: selectedRunIds,
        benchmark_run_id: benchmarkRunId,
        mode: compareMode,
        scope: compareScope,
        currency,
        cny_per_usd: currentProject?.cny_per_usd ?? 7.2,
      }),
    enabled: selectedRunIds.length > 0,
  })

  const jobsQuery = useQuery({
    queryKey: ['jobs', projectId],
    queryFn: () => apiClient.listJobs(projectId ?? undefined),
    refetchInterval: (query) => {
      const list = query.state.data?.jobs ?? []
      const hasActive = list.some((j) => j.status === 'QUEUED' || j.status === 'RUNNING')
      return hasActive ? 1500 : 12000
    },
  })
  const jobs = jobsQuery.data?.jobs ?? []

  const refreshAll = () => {
    void qc.invalidateQueries({ queryKey: ['projects'] })
    void qc.invalidateQueries({ queryKey: ['scenarios'] })
    void qc.invalidateQueries({ queryKey: ['runs'] })
    void qc.invalidateQueries({ queryKey: ['compare'] })
    void qc.invalidateQueries({ queryKey: ['jobs'] })
    void qc.invalidateQueries({ queryKey: ['shopfloor'] })
    void qc.invalidateQueries({ queryKey: ['timeseries'] })
    void qc.invalidateQueries({ queryKey: ['operations'] })
    void qc.invalidateQueries({ queryKey: ['traces'] })
    void qc.invalidateQueries({ queryKey: ['reconcile-engines'] })
    void qc.invalidateQueries({ queryKey: ['run-detail'] })
    void qc.invalidateQueries({ queryKey: ['simio-runs'] })
  }

  // 自动监听后台任务从 RUNNING/QUEUED -> COMPLETED 转变并刷新全部视图
  const activeJobIdsRef = useRef<Set<string>>(new Set())
  useEffect(() => {
    const prevActive = activeJobIdsRef.current
    const nextActive = new Set<string>()
    let newlyCompleted = false
    for (const j of jobs) {
      if (j.status === 'QUEUED' || j.status === 'RUNNING') {
        nextActive.add(j.job_id)
      } else if (j.status === 'COMPLETED' && prevActive.has(j.job_id)) {
        newlyCompleted = true
        const rid = typeof j.result?.run_id === 'string' ? j.result.run_id : null
        if (rid && !selectedRunIds.includes(rid)) {
          setSelectedRunIds([...selectedRunIds, rid])
        }
        pushToast('success', `后台任务完成：${j.job_type} (${j.scenario_id})`)
      }
    }
    activeJobIdsRef.current = nextActive
    if (newlyCompleted) {
      refreshAll()
    }
  }, [jobs]) // eslint-disable-line react-hooks/exhaustive-deps

  const handleSync = async () => {
    try {
      const res = await apiClient.syncWorkspace()
      pushToast('success', `工作区同步完成（导入运行 ${res.runs_imported} 条）`)
      refreshAll()
    } catch (err) {
      pushToast('error', err instanceof Error ? err.message : '同步失败')
    }
  }

  const handleLoadedProject = (loadedProjectId: string) => {
    setProjectId(loadedProjectId)
    void qc.invalidateQueries({ queryKey: ['project-examples'] })
    refreshAll()
  }

  const handleCreatedProject = (
    createdProjectId: string,
    templateId: 'blank' | 'distribution_only' | 'single_factory_multi_dc' | 'multi_factory_bom',
  ) => {
    setProjectId(createdProjectId)
    setActiveNav(templateId === 'blank' ? 'studio' : 'overview')
    refreshAll()
  }

  const handleExcelImported = (importedProjectId: string) => {
    setProjectId(importedProjectId)
    setActiveNav('overview')
    refreshAll()
  }

  const handleUnloadProject = async (targetProjectId: string) => {
    try {
      await apiClient.deleteProject(targetProjectId)
      pushToast('success', `已从工作区移出工程「${targetProjectId}」（示例库源文件保留）`)
      if (projectId === targetProjectId) {
        setProjectId(null)
      }
      void qc.invalidateQueries({ queryKey: ['project-examples'] })
      refreshAll()
    } catch (err) {
      pushToast('error', err instanceof Error ? err.message : '移出工程失败')
    }
  }

  const showEmptyWorkspace = !projectsQuery.isLoading && projects.length === 0

  return (
    <>
      <AppShell
        projects={projects}
        runs={runs}
        jobs={jobs}
        isSyncing={projectsQuery.isFetching}
        onSync={handleSync}
        onUnloadProject={handleUnloadProject}
      >
        {showEmptyWorkspace ? (
          <WorkspaceWelcomePanel
            onLoadedProject={handleLoadedProject}
            onSyncWorkspace={handleSync}
          />
        ) : (
          <>
            {activeNav === 'overview' && (
              <OverviewPage
                project={currentProject}
                scenarios={scenarios}
                comparison={compareQuery.data}
                isComparing={compareQuery.isFetching}
                onRefreshAll={refreshAll}
              />
            )}
            {activeNav === 'sop' && (
              <SopWorkbenchPage project={currentProject} scenarios={scenarios} />
            )}
            {activeNav === 'des' && (
              <DesWorkbenchPage
                project={currentProject}
                scenarios={scenarios}
                onRefreshAll={refreshAll}
              />
            )}
            {activeNav === 'financials' && (
              <FinancialsPage
                project={currentProject}
                comparison={compareQuery.data}
                onRefreshAll={refreshAll}
              />
            )}
            {activeNav === 'network' && (
              <NetworkGisPage project={currentProject} scenarios={scenarios} runs={runs} />
            )}
            {activeNav === 'operations' && (
              <OperationsCarbonPage comparison={compareQuery.data} />
            )}
            {activeNav === 'shopfloor' && (
              <ShopfloorTracePage
                project={currentProject}
                scenarios={scenarios}
                runs={runs}
                onRefreshAll={refreshAll}
              />
            )}
            {activeNav === 'simio' && (
              <SimioLabPage
                project={currentProject}
                scenarios={scenarios}
                runs={runs}
                onRefreshAll={refreshAll}
              />
            )}
            {activeNav === 'twin' && (
              <DigitalTwinPage
                project={currentProject}
                scenarios={scenarios}
                onRefreshAll={refreshAll}
              />
            )}
            {activeNav === 'governance' && (
              <GovernancePage
                project={currentProject}
                runs={runs}
                onRefreshAll={refreshAll}
              />
            )}
            {activeNav === 'studio' && (
              <DataStudioPage
                project={currentProject}
                scenarios={scenarios}
                jobs={jobs}
                onRefreshAll={refreshAll}
              />
            )}
          </>
        )}
      </AppShell>

      <RunBasketDrawer runs={runs} />
      <JobsDrawer jobs={jobs} />
      <CreateProjectModal onCreated={handleCreatedProject} />
      <ImportExcelProjectModal onImported={handleExcelImported} />
      <ExampleLibraryModal onLoadedProject={handleLoadedProject} />
      <DeriveScenarioModal
        projectId={projectId}
        scenarios={scenarios}
        onSuccess={refreshAll}
      />
      <ImportAlxModal
        onSuccess={(newRids) => {
          let next = [...selectedRunIds]
          for (const rid of newRids) {
            if (!next.includes(rid)) next = [...next, rid]
          }
          setSelectedRunIds(next)
          refreshAll()
        }}
      />

      {/* 非阻塞 Toast 容器 */}
      <div className="fixed right-5 bottom-5 z-50 flex flex-col gap-2">
        {toasts.map((t) => (
          <div
            key={t.id}
            className="surface-card flex items-center gap-2.5 px-3.5 py-2.5 text-xs shadow-lg"
          >
            {t.tone === 'success' && <CheckCircle2 className="h-4 w-4 text-[var(--positive)]" />}
            {t.tone === 'error' && <XCircle className="h-4 w-4 text-[var(--danger)]" />}
            {t.tone === 'info' && <Info className="h-4 w-4 text-[var(--accent-primary)]" />}
            <span>{t.message}</span>
            <button
              type="button"
              onClick={() => dismissToast(t.id)}
              className="ml-1 text-[var(--text-muted)] hover:text-[var(--text-primary)]"
            >
              <X className="h-3.5 w-3.5" />
            </button>
          </div>
        ))}
      </div>
    </>
  )
}

export default App
