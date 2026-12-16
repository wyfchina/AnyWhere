import { useState } from 'react'
import { X } from 'lucide-react'
import { apiClient } from '../api/client'
import type { ScenarioNode } from '../api/types'
import { useWorkspaceStore } from '../store/workspaceStore'

interface DeriveScenarioModalProps {
  projectId: string | null
  scenarios: ScenarioNode[]
  onSuccess: () => void
}

export function DeriveScenarioModal({
  projectId,
  scenarios,
  onSuccess,
}: DeriveScenarioModalProps) {
  const { deriveModalOpen, setDeriveModalOpen, pushToast } = useWorkspaceStore()
  const [scenarioId, setScenarioId] = useState('')
  const [description, setDescription] = useState('')
  const [parentId, setParentId] = useState('')
  const [demandScale, setDemandScale] = useState('1.0')
  const [safetyScale, setSafetyScale] = useState('1.2')
  const [changeoverScale, setChangeoverScale] = useState('0.85')
  const [submitting, setSubmitting] = useState(false)

  if (!deriveModalOpen || !projectId) return null

  const effectiveParent = parentId || scenarios[0]?.scenario_id || null

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault()
    if (!scenarioId.trim()) {
      pushToast('error', '请输入新变体场景 ID')
      return
    }
    setSubmitting(true)
    try {
      const ss = Number(safetyScale) || 1.0
      const co = Number(changeoverScale) || 1.0
      const dem = Number(demandScale) || 1.0
      await apiClient.deriveScenario(projectId, {
        scenario_id: scenarioId.trim(),
        description: description.trim() || `基于 ${effectiveParent ?? 'baseline'} 派生`,
        parent_scenario_id: effectiveParent,
        period_demand_multipliers: dem !== 1.0 ? { ALL: dem } : {},
        inventory_multipliers:
          ss !== 1.0
            ? [
                {
                  safety_stock_multiplier: ss,
                  target_max_multiplier: ss,
                  initial_on_hand_multiplier: 1.0,
                },
              ]
            : [],
        changeover_time_multiplier: co,
      })
      pushToast('success', `已派生场景 ${scenarioId.trim()} 并同步至工程库`)
      setScenarioId('')
      setDescription('')
      setDeriveModalOpen(false)
      onSuccess()
    } catch (err) {
      pushToast('error', err instanceof Error ? err.message : '派生场景失败')
    } finally {
      setSubmitting(false)
    }
  }

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4 backdrop-blur-[1px]">
      <div className="surface-card w-full max-w-md p-5">
        <div className="flex items-center justify-between border-b border-[var(--border-subtle)] pb-3">
          <div>
            <h2 className="text-base font-semibold">派生 Base + Overlay 变体场景</h2>
            <p className="mt-0.5 text-xs text-[var(--text-muted)]">
              直接写入案例 scenarios/*.yaml 并幂等入库 project.sqlite
            </p>
          </div>
          <button
            type="button"
            onClick={() => setDeriveModalOpen(false)}
            className="rounded-md p-1 text-[var(--text-muted)] hover:bg-[var(--bg-surface-muted)]"
          >
            <X className="h-4 w-4" />
          </button>
        </div>

        <form onSubmit={handleSubmit} className="mt-4 space-y-3.5 text-xs">
          <div>
            <label className="mb-1 block font-medium text-[var(--text-secondary)]">
              父场景（继承谱系）
            </label>
            <select
              value={effectiveParent ?? ''}
              onChange={(e) => setParentId(e.target.value)}
              className="h-9 w-full rounded-md border border-[var(--border-subtle)] bg-[var(--bg-canvas)] px-3 outline-none focus:border-[var(--accent-primary)]"
            >
              {scenarios.map((sc) => (
                <option key={sc.scenario_id} value={sc.scenario_id}>
                  {sc.scenario_id}
                </option>
              ))}
            </select>
          </div>

          <div>
            <label className="mb-1 block font-medium text-[var(--text-secondary)]">
              新场景 ID（英文/下划线）
            </label>
            <input
              type="text"
              required
              value={scenarioId}
              onChange={(e) => setScenarioId(e.target.value)}
              placeholder="例如 Buffer_Plus20_QuickCO"
              className="h-9 w-full rounded-md border border-[var(--border-subtle)] bg-[var(--bg-canvas)] px-3 outline-none focus:border-[var(--accent-primary)]"
            />
          </div>

          <div>
            <label className="mb-1 block font-medium text-[var(--text-secondary)]">
              业务假设说明
            </label>
            <input
              type="text"
              value={description}
              onChange={(e) => setDescription(e.target.value)}
              placeholder="例如 提升安全库存 20% + SMED 换型降耗 15%"
              className="h-9 w-full rounded-md border border-[var(--border-subtle)] bg-[var(--bg-canvas)] px-3 outline-none focus:border-[var(--accent-primary)]"
            />
          </div>

          <div className="grid grid-cols-3 gap-2.5">
            <div>
              <label className="mb-1 block font-medium text-[var(--text-secondary)]">需求倍率</label>
              <input
                type="number"
                step="0.05"
                min="0.1"
                value={demandScale}
                onChange={(e) => setDemandScale(e.target.value)}
                className="num h-9 w-full rounded-md border border-[var(--border-subtle)] bg-[var(--bg-canvas)] px-2.5 outline-none focus:border-[var(--accent-primary)]"
              />
            </div>
            <div>
              <label className="mb-1 block font-medium text-[var(--text-secondary)]">安全库存倍率</label>
              <input
                type="number"
                step="0.05"
                min="0.1"
                value={safetyScale}
                onChange={(e) => setSafetyScale(e.target.value)}
                className="num h-9 w-full rounded-md border border-[var(--border-subtle)] bg-[var(--bg-canvas)] px-2.5 outline-none focus:border-[var(--accent-primary)]"
              />
            </div>
            <div>
              <label className="mb-1 block font-medium text-[var(--text-secondary)]">换型耗时倍率</label>
              <input
                type="number"
                step="0.05"
                min="0.1"
                value={changeoverScale}
                onChange={(e) => setChangeoverScale(e.target.value)}
                className="num h-9 w-full rounded-md border border-[var(--border-subtle)] bg-[var(--bg-canvas)] px-2.5 outline-none focus:border-[var(--accent-primary)]"
              />
            </div>
          </div>

          <div className="flex justify-end gap-2 border-t border-[var(--border-subtle)] pt-3">
            <button
              type="button"
              onClick={() => setDeriveModalOpen(false)}
              className="h-8 rounded-md border border-[var(--border-subtle)] px-3.5 font-medium text-[var(--text-secondary)] hover:bg-[var(--bg-surface-muted)]"
            >
              取消
            </button>
            <button
              type="submit"
              disabled={submitting}
              className="h-8 rounded-md bg-[var(--accent-primary)] px-4 font-medium text-white hover:bg-[var(--accent-primary-hover)] disabled:opacity-50"
            >
              {submitting ? '正在派生...' : '创建并入库'}
            </button>
          </div>
        </form>
      </div>
    </div>
  )
}
