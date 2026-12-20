import { useQuery } from '@tanstack/react-query'
import { BookOpen, CheckCircle2, Play, X } from 'lucide-react'
import { useState } from 'react'
import { apiClient } from '../api/client'
import type { ExampleProjectItem } from '../api/types'
import { useWorkspaceStore } from '../store/workspaceStore'

interface ExampleLibraryModalProps {
  onLoadedProject: (projectId: string) => void
}

export function ExampleLibraryModal({ onLoadedProject }: ExampleLibraryModalProps) {
  const { exampleModalOpen, setExampleModalOpen, pushToast } = useWorkspaceStore()
  const [includeDemoRuns, setIncludeDemoRuns] = useState(true)
  const [loadingId, setLoadingId] = useState<string | null>(null)

  const examplesQuery = useQuery({
    queryKey: ['project-examples'],
    queryFn: apiClient.listExamples,
    enabled: exampleModalOpen,
  })
  const examples: ExampleProjectItem[] = examplesQuery.data?.examples ?? []

  if (!exampleModalOpen) return null

  const handleLoad = async (ex: ExampleProjectItem) => {
    setLoadingId(ex.example_id)
    try {
      const res = await apiClient.loadExample(ex.example_id, includeDemoRuns)
      pushToast(
        'success',
        `已载入示例工程「${res.project_id}」（${res.scenarios.length} 个方案，${res.runs_imported} 组参考运行）`,
      )
      setExampleModalOpen(false)
      onLoadedProject(res.project_id)
    } catch (err) {
      pushToast('error', err instanceof Error ? err.message : '载入示例工程失败')
    } finally {
      setLoadingId(null)
    }
  }

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4 backdrop-blur-[1px]">
      <div className="surface-card w-full max-w-xl p-5">
        <div className="flex items-center justify-between border-b border-[var(--border-subtle)] pb-3">
          <div className="flex items-center gap-2">
            <BookOpen className="h-4 w-4 text-[var(--accent-primary)]" />
            <div>
              <h2 className="text-base font-semibold text-[var(--text-primary)]">内置示例库</h2>
              <p className="mt-0.5 text-xs text-[var(--text-muted)]">
                按需将内置示例工程载入工作台，不使用时可从顶部移出。
              </p>
            </div>
          </div>
          <button
            type="button"
            onClick={() => setExampleModalOpen(false)}
            className="rounded-md p-1 text-[var(--text-muted)] hover:bg-[var(--bg-surface-muted)]"
          >
            <X className="h-4 w-4" />
          </button>
        </div>

        <div className="mt-3 flex items-center justify-between text-xs text-[var(--text-secondary)]">
          <span>共发现 {examples.length} 个可用示例</span>
          <label className="flex cursor-pointer items-center gap-2">
            <input
              type="checkbox"
              checked={includeDemoRuns}
              onChange={(e) => setIncludeDemoRuns(e.target.checked)}
              className="rounded border-[var(--border-subtle)]"
            />
            <span>同时载入参考运行快照</span>
          </label>
        </div>

        <div className="mt-3 max-h-[60vh] space-y-3 overflow-y-auto pr-1">
          {examplesQuery.isLoading ? (
            <div className="py-8 text-center text-xs text-[var(--text-muted)]">正在扫描示例库...</div>
          ) : examples.length === 0 ? (
            <div className="py-8 text-center text-xs text-[var(--text-muted)]">当前没有可用的示例工程。</div>
          ) : (
            examples.map((ex) => {
              const busy = loadingId === ex.example_id
              return (
                <div
                  key={ex.example_id}
                  className="flex items-center justify-between gap-4 rounded-lg border border-[var(--border-subtle)] p-3.5"
                >
                  <div className="min-w-0 flex-1">
                    <div className="flex items-center gap-2">
                      <span className="text-sm font-semibold text-[var(--text-primary)]">{ex.project_id}</span>
                      {ex.already_loaded && (
                        <span className="inline-flex items-center gap-1 rounded-full bg-emerald-500/10 px-2 py-0.5 text-[10px] font-medium text-emerald-600">
                          <CheckCircle2 className="h-3 w-3" />
                          已载入
                        </span>
                      )}
                    </div>
                    <p className="mt-1 text-xs text-[var(--text-secondary)]">{ex.description}</p>
                    <div className="mt-1.5 text-[11px] text-[var(--text-muted)]">
                      {ex.horizon_weeks} 周 · {ex.currency} · {ex.site_count} 站点 · {ex.sku_count} 物料 ·{' '}
                      {ex.scenario_count} 方案
                      {ex.has_demo_runs ? ` · 含 ${ex.demo_runs_count} 组参考结果` : ''}
                    </div>
                  </div>
                  <button
                    type="button"
                    disabled={busy}
                    onClick={() => void handleLoad(ex)}
                    className="inline-flex h-8 shrink-0 items-center gap-1.5 rounded-md bg-[var(--accent-primary)] px-3 text-xs font-medium text-white hover:opacity-90 disabled:opacity-50"
                  >
                    <Play className="h-3.5 w-3.5" />
                    <span>{busy ? '载入中...' : ex.already_loaded ? '重载入' : '载入'}</span>
                  </button>
                </div>
              )
            })
          )}
        </div>
      </div>
    </div>
  )
}
