import { CheckCircle2, Clock, Loader2, X, XCircle } from 'lucide-react'
import type { AsyncJob } from '../api/types'
import { useWorkspaceStore } from '../store/workspaceStore'

interface JobsDrawerProps {
  jobs: AsyncJob[]
}

export function JobsDrawer({ jobs }: JobsDrawerProps) {
  const { jobsOpen, setJobsOpen, toggleRunInBasket, selectedRunIds } = useWorkspaceStore()
  if (!jobsOpen) return null

  return (
    <div className="fixed inset-0 z-50 flex justify-end bg-black/35 backdrop-blur-[1px]">
      <div
        className="flex h-full w-full max-w-md flex-col border-l border-[var(--border-subtle)] bg-[var(--bg-surface)]"
        style={{ boxShadow: 'var(--shadow-drawer)' }}
      >
        <div className="flex items-center justify-between border-b border-[var(--border-subtle)] px-5 py-4">
          <div>
            <h2 className="text-base font-semibold">后台异步仿真队列</h2>
            <p className="mt-0.5 text-xs text-[var(--text-muted)]">
              由 SQLite 持久化记录快循环、蒙特卡洛与基线校准进度
            </p>
          </div>
          <button
            type="button"
            onClick={() => setJobsOpen(false)}
            className="rounded-md p-1.5 text-[var(--text-muted)] hover:bg-[var(--bg-surface-muted)]"
          >
            <X className="h-4 w-4" />
          </button>
        </div>

        <div className="flex-1 space-y-2.5 overflow-y-auto p-4">
          {jobs.length === 0 && (
            <div className="rounded-lg border border-dashed border-[var(--border-subtle)] p-6 text-center text-xs text-[var(--text-muted)]">
              暂无后台任务记录
            </div>
          )}

          {jobs.map((job) => {
            const runId = typeof job.result?.run_id === 'string' ? job.result.run_id : null
            const inBasket = runId ? selectedRunIds.includes(runId) : false

            return (
              <div
                key={job.job_id}
                className="rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-canvas)] p-3.5"
              >
                <div className="flex items-center justify-between gap-2">
                  <div className="flex items-center gap-2">
                    {job.status === 'COMPLETED' && (
                      <CheckCircle2 className="h-4 w-4 text-[var(--positive)]" />
                    )}
                    {job.status === 'FAILED' && (
                      <XCircle className="h-4 w-4 text-[var(--danger)]" />
                    )}
                    {job.status === 'RUNNING' && (
                      <Loader2 className="h-4 w-4 animate-spin text-[var(--accent-primary)]" />
                    )}
                    {job.status === 'QUEUED' && (
                      <Clock className="h-4 w-4 text-[var(--warning)]" />
                    )}
                    <span className="text-xs font-semibold">{job.job_type}</span>
                    <span className="text-xs text-[var(--text-secondary)]">{job.scenario_id}</span>
                  </div>
                  <span className="num text-[11px] font-medium text-[var(--text-muted)]">
                    {Math.round(job.progress_pct)}%
                  </span>
                </div>

                <div className="mt-2 h-1.5 w-full overflow-hidden rounded-full bg-[var(--bg-surface-muted)]">
                  <div
                    className={`h-full transition-all duration-300 ${
                      job.status === 'FAILED'
                        ? 'bg-[var(--danger)]'
                        : job.status === 'COMPLETED'
                          ? 'bg-[var(--positive)]'
                          : 'bg-[var(--accent-primary)]'
                    }`}
                    style={{ width: `${Math.max(4, Math.min(100, job.progress_pct))}%` }}
                  />
                </div>

                <div className="mt-2 text-xs text-[var(--text-secondary)]">{job.message}</div>

                {runId && (
                  <div className="mt-2.5 flex items-center justify-between border-t border-[var(--border-subtle)] pt-2 text-[11px]">
                    <span className="mono text-[var(--text-muted)]">{runId}</span>
                    <button
                      type="button"
                      onClick={() => toggleRunInBasket(runId)}
                      className="font-medium text-[var(--accent-primary)] hover:underline"
                    >
                      {inBasket ? '已在对比篮' : '+ 加入对比篮'}
                    </button>
                  </div>
                )}
              </div>
            )
          })}
        </div>
      </div>
    </div>
  )
}
