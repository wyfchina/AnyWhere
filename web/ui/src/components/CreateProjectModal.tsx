import { useQuery } from '@tanstack/react-query'
import { Check, Factory, FolderPlus, Truck, X } from 'lucide-react'
import { useState } from 'react'
import { apiClient } from '../api/client'
import type { ProjectTemplateId, ProjectTemplateItem } from '../api/types'
import { useWorkspaceStore } from '../store/workspaceStore'

interface CreateProjectModalProps {
  onCreated: (projectId: string, templateId: ProjectTemplateId) => void
}

export function CreateProjectModal({ onCreated }: CreateProjectModalProps) {
  const { createProjectModalOpen, setCreateProjectModalOpen, pushToast } = useWorkspaceStore()

  const [templateId, setTemplateId] = useState<ProjectTemplateId>('distribution_only')
  const [projectId, setProjectId] = useState('')
  const [description, setDescription] = useState('')
  const [horizonStart, setHorizonStart] = useState('2027-01-04')
  const [horizonWeeks, setHorizonWeeks] = useState('12')
  const [currency, setCurrency] = useState<'CNY' | 'USD'>('CNY')
  const [cnyPerUsd, setCnyPerUsd] = useState('7.2')
  const [submitting, setSubmitting] = useState(false)

  const templatesQuery = useQuery({
    queryKey: ['project-templates'],
    queryFn: apiClient.listProjectTemplates,
    enabled: createProjectModalOpen,
  })
  const templates: ProjectTemplateItem[] = templatesQuery.data?.templates ?? []

  if (!createProjectModalOpen) return null

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault()
    const cleanId = projectId.trim()
    if (!cleanId) {
      pushToast('error', '请填写工程编号（仅支持字母、数字、下划线或连字符）')
      return
    }
    setSubmitting(true)
    try {
      const res = await apiClient.createProject({
        project_id: cleanId,
        template_id: templateId,
        description: description.trim(),
        horizon_start: horizonStart || '2027-01-04',
        horizon_weeks: Math.max(1, Math.min(104, Number(horizonWeeks) || 12)),
        currency,
        alx_export_currency: currency === 'USD' ? 'USD' : 'USD',
        cny_per_usd: Math.max(0.1, Number(cnyPerUsd) || 7.2),
      })
      pushToast('success', `已创建工程「${res.project_id}」并初始化基线方案`)
      setProjectId('')
      setDescription('')
      setCreateProjectModalOpen(false)
      onCreated(res.project_id, templateId)
    } catch (err) {
      pushToast('error', err instanceof Error ? err.message : '创建工程失败')
    } finally {
      setSubmitting(false)
    }
  }

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4 backdrop-blur-[1px]">
      <div className="surface-card max-h-[90vh] w-full max-w-2xl overflow-y-auto p-5">
        <div className="flex items-center justify-between border-b border-[var(--border-subtle)] pb-3">
          <div className="flex items-center gap-2">
            <FolderPlus className="h-4 w-4 text-[var(--accent-primary)]" />
            <div>
              <h2 className="text-base font-semibold text-[var(--text-primary)]">新建规划工程</h2>
              <p className="mt-0.5 text-xs text-[var(--text-muted)]">
                选择行业结构模板并设置计划周期与币种口径，生成后可直接编辑主数据或运行仿真优化。
              </p>
            </div>
          </div>
          <button
            type="button"
            onClick={() => setCreateProjectModalOpen(false)}
            className="rounded-md p-1 text-[var(--text-muted)] hover:bg-[var(--bg-surface-muted)]"
          >
            <X className="h-4 w-4" />
          </button>
        </div>

        <form onSubmit={handleSubmit} className="mt-4 space-y-4 text-xs">
          <div>
            <div className="mb-2 font-medium text-[var(--text-secondary)]">1. 选择起手结构模板</div>
            {templatesQuery.isLoading ? (
              <div className="py-4 text-center text-[var(--text-muted)]">正在加载模板...</div>
            ) : (
              <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-2">
                {templates.map((tpl) => {
                  const selected = templateId === tpl.template_id
                  return (
                    <button
                      key={tpl.template_id}
                      type="button"
                      onClick={() => setTemplateId(tpl.template_id)}
                      className={`flex flex-col justify-between rounded-lg border p-3 text-left transition-colors ${
                        selected
                          ? 'border-[var(--accent-primary)] bg-[var(--accent-primary-soft)]/35'
                          : 'border-[var(--border-subtle)] bg-[var(--bg-surface)] hover:border-[var(--accent-primary)]/40'
                      }`}
                    >
                      <div>
                        <div className="flex items-center justify-between gap-2">
                          <span className="flex items-center gap-1.5 font-semibold text-[var(--text-primary)]">
                            {tpl.has_manufacturing ? (
                              <Factory className="h-3.5 w-3.5 text-[var(--accent-primary)]" />
                            ) : (
                              <Truck className="h-3.5 w-3.5 text-[var(--accent-primary)]" />
                            )}
                            {tpl.name}
                          </span>
                          {selected && <Check className="h-3.5 w-3.5 shrink-0 text-[var(--accent-primary)]" />}
                        </div>
                        <div className="mt-1 inline-block rounded bg-[var(--bg-surface-muted)] px-1.5 py-0.5 text-[10px] text-[var(--text-muted)]">
                          {tpl.badge}
                        </div>
                        <p className="mt-1.5 text-[11px] leading-relaxed text-[var(--text-secondary)]">
                          {tpl.description}
                        </p>
                      </div>
                      <div className="mt-2 border-t border-[var(--border-subtle)]/70 pt-1.5 text-[10px] text-[var(--text-muted)]">
                        {tpl.preview_counts.sites > 0
                          ? `预置 ${tpl.preview_counts.sites} 站点（${tpl.preview_counts.factories} 厂 / ${tpl.preview_counts.dcs} 仓 / ${tpl.preview_counts.customers} 客）· ${tpl.preview_counts.skus} 物料`
                          : '纯空结构（仅保留标准列头，零预设节点）'}
                      </div>
                    </button>
                  )
                })}
              </div>
            )}
          </div>

          <div className="space-y-3 border-t border-[var(--border-subtle)] pt-3">
            <div className="font-medium text-[var(--text-secondary)]">2. 基本工程参数</div>
            <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
              <label className="block">
                <span className="text-[var(--text-secondary)]">工程编号（唯一标识）*</span>
                <input
                  type="text"
                  required
                  value={projectId}
                  onChange={(e) => setProjectId(e.target.value)}
                  placeholder="例如：east_coldchain_2027"
                  className="mt-1 h-8 w-full rounded-md border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-2.5 text-xs outline-none focus:border-[var(--accent-primary)]"
                />
              </label>
              <label className="block">
                <span className="text-[var(--text-secondary)]">业务说明</span>
                <input
                  type="text"
                  value={description}
                  onChange={(e) => setDescription(e.target.value)}
                  placeholder="例如：华东区域仓网与干线补货规划"
                  className="mt-1 h-8 w-full rounded-md border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-2.5 text-xs outline-none focus:border-[var(--accent-primary)]"
                />
              </label>
            </div>

            <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
              <label className="block">
                <span className="text-[var(--text-secondary)]">计划起始日</span>
                <input
                  type="date"
                  value={horizonStart}
                  onChange={(e) => setHorizonStart(e.target.value)}
                  className="mt-1 h-8 w-full rounded-md border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-2 text-xs outline-none focus:border-[var(--accent-primary)]"
                />
              </label>
              <label className="block">
                <span className="text-[var(--text-secondary)]">计划周数</span>
                <input
                  type="number"
                  min={1}
                  max={104}
                  value={horizonWeeks}
                  onChange={(e) => setHorizonWeeks(e.target.value)}
                  className="mt-1 h-8 w-full rounded-md border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-2 text-xs outline-none focus:border-[var(--accent-primary)]"
                />
              </label>
              <label className="block">
                <span className="text-[var(--text-secondary)]">本位币</span>
                <select
                  value={currency}
                  onChange={(e) => setCurrency(e.target.value as 'CNY' | 'USD')}
                  className="mt-1 h-8 w-full rounded-md border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-2 text-xs outline-none focus:border-[var(--accent-primary)]"
                >
                  <option value="CNY">CNY（人民币）</option>
                  <option value="USD">USD（美元）</option>
                </select>
              </label>
              <label className="block">
                <span className="text-[var(--text-secondary)]">汇率 (CNY/USD)</span>
                <input
                  type="number"
                  step="0.1"
                  min="0.1"
                  value={cnyPerUsd}
                  onChange={(e) => setCnyPerUsd(e.target.value)}
                  className="mt-1 h-8 w-full rounded-md border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-2 text-xs outline-none focus:border-[var(--accent-primary)]"
                />
              </label>
            </div>
          </div>

          <div className="flex justify-end gap-2 border-t border-[var(--border-subtle)] pt-3">
            <button
              type="button"
              onClick={() => setCreateProjectModalOpen(false)}
              className="h-8 rounded-md border border-[var(--border-subtle)] px-3 font-medium text-[var(--text-secondary)] hover:bg-[var(--bg-surface-muted)]"
            >
              取消
            </button>
            <button
              type="submit"
              disabled={submitting}
              className="h-8 rounded-md bg-[var(--accent-primary)] px-4 font-medium text-white hover:opacity-90 disabled:opacity-50"
            >
              {submitting ? '正在生成...' : '创建并进入工程'}
            </button>
          </div>
        </form>
      </div>
    </div>
  )
}
