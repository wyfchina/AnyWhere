import { useQuery } from '@tanstack/react-query'
import {
  BookOpen,
  Boxes,
  CalendarRange,
  CheckCircle2,
  FileSpreadsheet,
  FolderPlus,
  Layers,
  MapPin,
  Play,
  RefreshCw,
} from 'lucide-react'
import { useState } from 'react'
import { apiClient } from '../api/client'
import type { ExampleProjectItem } from '../api/types'
import { useWorkspaceStore } from '../store/workspaceStore'

interface WorkspaceWelcomePanelProps {
  onLoadedProject: (projectId: string) => void
  onSyncWorkspace: () => void
}

export function WorkspaceWelcomePanel({
  onLoadedProject,
  onSyncWorkspace,
}: WorkspaceWelcomePanelProps) {
  const { pushToast, setCreateProjectModalOpen, setExcelImportModalOpen } = useWorkspaceStore()
  const [includeDemoRuns, setIncludeDemoRuns] = useState(true)
  const [loadingExampleId, setLoadingExampleId] = useState<string | null>(null)

  const examplesQuery = useQuery({
    queryKey: ['project-examples'],
    queryFn: apiClient.listExamples,
  })
  const examples: ExampleProjectItem[] = examplesQuery.data?.examples ?? []

  const handleLoad = async (ex: ExampleProjectItem) => {
    setLoadingExampleId(ex.example_id)
    try {
      const res = await apiClient.loadExample(ex.example_id, includeDemoRuns)
      pushToast(
        'success',
        `已载入示例工程「${res.project_id}」（${res.scenarios.length} 个方案，${res.runs_imported} 组参考运行）`,
      )
      onLoadedProject(res.project_id)
    } catch (err) {
      pushToast('error', err instanceof Error ? err.message : '载入示例工程失败')
    } finally {
      setLoadingExampleId(null)
    }
  }

  return (
    <div className="mx-auto max-w-5xl space-y-5 py-4">
      <section className="surface-card p-6">
        <div className="flex flex-wrap items-start justify-between gap-4">
          <div className="max-w-2xl">
            <div className="inline-flex items-center gap-1.5 rounded-full bg-[var(--accent-primary-soft)] px-2.5 py-1 text-[11px] font-medium text-[var(--accent-primary)]">
              <Layers className="h-3.5 w-3.5" />
              <span>通用计划与物流工作台 · 空工作区就绪</span>
            </div>
            <h1 className="mt-3 text-xl font-semibold tracking-tight text-[var(--text-primary)]">
              当前工作区暂无已载入的计划工程
            </h1>
            <p className="mt-1.5 text-xs leading-relaxed text-[var(--text-secondary)]">
              平台已脱离固定行业案例，可独立承接企业实际网络、库存与运输规划。你可以从下方按需载入内置示例体验完整分析流程，或将已有工程包放入工作区后点击「扫描同步」。
            </p>
          </div>
          <button
            type="button"
            onClick={onSyncWorkspace}
            className="inline-flex h-8 items-center gap-1.5 rounded-md border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-3 text-xs font-medium text-[var(--text-secondary)] hover:bg-[var(--bg-surface-muted)]"
          >
            <RefreshCw className="h-3.5 w-3.5" />
            <span>扫描本地工程</span>
          </button>
        </div>

        <div className="mt-5 grid grid-cols-1 gap-3 md:grid-cols-3">
          <button
            type="button"
            onClick={() => setCreateProjectModalOpen(true)}
            className="flex flex-col justify-between rounded-lg border border-[var(--accent-primary)]/50 bg-[var(--accent-primary-soft)]/35 p-4 text-left transition-colors hover:border-[var(--accent-primary)]"
          >
            <div>
              <div className="flex items-center justify-between gap-2 text-xs font-semibold text-[var(--accent-primary)]">
                <span className="flex items-center gap-2">
                  <FolderPlus className="h-4 w-4" />
                  <span>新建空白 / 行业模板工程</span>
                </span>
                <span className="rounded bg-[var(--accent-primary)] px-1.5 py-0.5 text-[10px] font-medium text-white">
                  向导创建
                </span>
              </div>
              <p className="mt-1.5 text-[11px] leading-relaxed text-[var(--text-secondary)]">
                按空白工程、纯分销物流网络（无工厂）、单厂多仓或集团多基地模板，向导式一键生成标准工程并立即可用。
              </p>
            </div>
          </button>

          <button
            type="button"
            onClick={() => setExcelImportModalOpen(true)}
            className="flex flex-col justify-between rounded-lg border border-[var(--accent-primary)]/45 bg-[var(--bg-surface)] p-4 text-left transition-colors hover:border-[var(--accent-primary)]"
          >
            <div>
              <div className="flex items-center justify-between gap-2 text-xs font-semibold text-[var(--text-primary)]">
                <span className="flex items-center gap-2">
                  <FileSpreadsheet className="h-4 w-4 text-[var(--accent-primary)]" />
                  <span>多表 Excel 一键校验建库</span>
                </span>
                <span className="rounded bg-emerald-600/15 px-1.5 py-0.5 text-[10px] font-medium text-emerald-700">
                  已就绪
                </span>
              </div>
              <p className="mt-1.5 text-[11px] leading-relaxed text-[var(--text-secondary)]">
                下载标准计划主数据模板并批量上传，自动完成逐表数据类型、外键与图边拓扑校验后一键建库。
              </p>
            </div>
          </button>

          <div className="rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-surface)] p-4">
            <div className="flex items-center gap-2 text-xs font-semibold text-[var(--text-primary)]">
              <BookOpen className="h-4 w-4 text-[var(--accent-primary)]" />
              <span>按需载入内置示例库</span>
            </div>
            <p className="mt-1.5 text-[11px] leading-relaxed text-[var(--text-secondary)]">
              随时载入下方参考示例熟悉 S&OP、离散事件仿真、路径优化与风险推演，不需要时可从顶部移出工作区。
            </p>
          </div>
        </div>
      </section>

      <section className="surface-card p-6">
        <div className="flex flex-wrap items-center justify-between gap-3 border-b border-[var(--border-subtle)] pb-3">
          <div>
            <h2 className="text-sm font-semibold text-[var(--text-primary)]">可用内置示例工程</h2>
            <p className="mt-0.5 text-xs text-[var(--text-muted)]">
              按需载入后才写入当前工作台，移出工作区时不会删除示例源文件。
            </p>
          </div>
          <label className="flex cursor-pointer items-center gap-2 text-xs text-[var(--text-secondary)]">
            <input
              type="checkbox"
              checked={includeDemoRuns}
              onChange={(e) => setIncludeDemoRuns(e.target.checked)}
              className="rounded border-[var(--border-subtle)]"
            />
            <span>同时载入已验证参考运行快照</span>
          </label>
        </div>

        {examplesQuery.isLoading ? (
          <div className="py-8 text-center text-xs text-[var(--text-muted)]">正在检索可用示例工程...</div>
        ) : examples.length === 0 ? (
          <div className="py-8 text-center text-xs text-[var(--text-muted)]">
            当前未发现内置示例工程，可先配置工程包后点击上方「扫描本地工程」。
          </div>
        ) : (
          <div className="mt-4 grid grid-cols-1 gap-4 md:grid-cols-2">
            {examples.map((ex) => {
              const busy = loadingExampleId === ex.example_id
              return (
                <div
                  key={ex.example_id}
                  className="flex flex-col justify-between rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] p-4 transition-colors hover:border-[var(--accent-primary)]/50"
                >
                  <div>
                    <div className="flex items-start justify-between gap-2">
                      <div>
                        <div className="text-sm font-semibold text-[var(--text-primary)]">
                          {ex.project_id}
                        </div>
                        <p className="mt-1 text-xs leading-relaxed text-[var(--text-secondary)]">
                          {ex.description}
                        </p>
                      </div>
                      {ex.already_loaded && (
                        <span className="inline-flex shrink-0 items-center gap-1 rounded-full bg-emerald-500/10 px-2 py-0.5 text-[11px] font-medium text-emerald-600">
                          <CheckCircle2 className="h-3 w-3" />
                          已在工作区
                        </span>
                      )}
                    </div>

                    <div className="mt-3 flex flex-wrap gap-2 text-[11px] text-[var(--text-muted)]">
                      <span className="inline-flex items-center gap-1 rounded bg-[var(--bg-surface-muted)] px-2 py-0.5">
                        <CalendarRange className="h-3 w-3" />
                        {ex.horizon_weeks} 周 · {ex.currency}
                      </span>
                      <span className="inline-flex items-center gap-1 rounded bg-[var(--bg-surface-muted)] px-2 py-0.5">
                        <MapPin className="h-3 w-3" />
                        {ex.site_count} 站点
                      </span>
                      <span className="inline-flex items-center gap-1 rounded bg-[var(--bg-surface-muted)] px-2 py-0.5">
                        <Boxes className="h-3 w-3" />
                        {ex.sku_count} 物料
                      </span>
                      <span className="inline-flex items-center gap-1 rounded bg-[var(--bg-surface-muted)] px-2 py-0.5">
                        <Layers className="h-3 w-3" />
                        {ex.scenario_count} 对比方案
                      </span>
                      {ex.has_demo_runs && (
                        <span className="inline-flex items-center gap-1 rounded bg-[var(--bg-surface-muted)] px-2 py-0.5">
                          含 {ex.demo_runs_count} 组参考结果
                        </span>
                      )}
                    </div>
                  </div>

                  <div className="mt-4 flex justify-end border-t border-[var(--border-subtle)] pt-3">
                    <button
                      type="button"
                      disabled={busy}
                      onClick={() => void handleLoad(ex)}
                      className="inline-flex h-8 items-center gap-1.5 rounded-md bg-[var(--accent-primary)] px-3.5 text-xs font-medium text-white hover:opacity-90 disabled:opacity-50"
                    >
                      <Play className="h-3.5 w-3.5" />
                      <span>{busy ? '正在载入...' : ex.already_loaded ? '重新载入并切换' : '一键载入示例工程'}</span>
                    </button>
                  </div>
                </div>
              )
            })}
          </div>
        )}
      </section>
    </div>
  )
}
