import {
  AlertTriangle,
  CheckCircle2,
  Download,
  FileSpreadsheet,
  Play,
  Upload,
  X,
} from 'lucide-react'
import { useState } from 'react'
import { apiClient } from '../api/client'
import type { ExcelImportResponse, ProjectTemplateId } from '../api/types'
import { useWorkspaceStore } from '../store/workspaceStore'

interface ImportExcelProjectModalProps {
  onImported: (projectId: string) => void
}

const TEMPLATE_DOWNLOAD_OPTIONS: Array<{ id: ProjectTemplateId; label: string }> = [
  { id: 'distribution_only', label: '纯分销物流网络（含样例数据）' },
  { id: 'single_factory_multi_dc', label: '单厂多仓产销网络（含样例数据）' },
  { id: 'multi_factory_bom', label: '多厂多级物料清单网络（含样例数据）' },
  { id: 'blank', label: '纯空白结构模板（仅表头与批注）' },
]

export function ImportExcelProjectModal({ onImported }: ImportExcelProjectModalProps) {
  const { excelImportModalOpen, setExcelImportModalOpen, pushToast } = useWorkspaceStore()

  const [tplId, setTplId] = useState<ProjectTemplateId>('distribution_only')
  const [selectedFile, setSelectedFile] = useState<File | null>(null)
  const [projectId, setProjectId] = useState('')
  const [description, setDescription] = useState('')
  const [checking, setChecking] = useState(false)
  const [committing, setCommitting] = useState(false)
  const [report, setReport] = useState<ExcelImportResponse | null>(null)

  if (!excelImportModalOpen) return null

  const handleDownloadTemplate = () => {
    const url = apiClient.getMasterExcelTemplateUrl(tplId, tplId !== 'blank')
    window.open(url, '_blank', 'noopener,noreferrer')
    pushToast('info', '正在下载标准多表 Excel 主数据模板')
  }

  const handleValidate = async () => {
    if (!selectedFile) {
      pushToast('error', '请先选择需要导入的 Excel 工作簿')
      return
    }
    setChecking(true)
    try {
      const res = await apiClient.importProjectExcel(selectedFile, {
        projectId,
        description,
        dryRun: true,
      })
      setReport(res)
      if (res.valid) {
        pushToast('success', `全部工作表体检通过（共 ${res.summary.sites_count} 站点 / ${res.summary.orders_count} 笔订单）`)
      } else {
        pushToast('error', `检测到 ${res.total_errors} 处异常，请根据下方明细修正后再建库`)
      }
    } catch (err) {
      pushToast('error', err instanceof Error ? err.message : 'Excel 预校验失败')
    } finally {
      setChecking(false)
    }
  }

  const handleCommit = async () => {
    if (!selectedFile) return
    setCommitting(true)
    try {
      const res = await apiClient.importProjectExcel(selectedFile, {
        projectId,
        description,
        dryRun: false,
      })
      pushToast('success', `已导入并建立新工程「${res.project_id}」`)
      setReport(null)
      setSelectedFile(null)
      setProjectId('')
      setDescription('')
      setExcelImportModalOpen(false)
      onImported(res.project_id)
    } catch (err) {
      pushToast('error', err instanceof Error ? err.message : 'Excel 建库失败')
    } finally {
      setCommitting(false)
    }
  }

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4 backdrop-blur-[1px]">
      <div className="surface-card max-h-[90vh] w-full max-w-3xl overflow-y-auto p-5">
        <div className="flex items-center justify-between border-b border-[var(--border-subtle)] pb-3">
          <div className="flex items-center gap-2">
            <FileSpreadsheet className="h-4 w-4 text-[var(--accent-primary)]" />
            <div>
              <h2 className="text-base font-semibold text-[var(--text-primary)]">
                多表 Excel 一键校验建库
              </h2>
              <p className="mt-0.5 text-xs text-[var(--text-muted)]">
                先下载标准多工作表模板整理企业主数据，再回传执行逐表类型、外键与拓扑关系校验并生成独立工程。
              </p>
            </div>
          </div>
          <button
            type="button"
            onClick={() => setExcelImportModalOpen(false)}
            className="rounded-md p-1 text-[var(--text-muted)] hover:bg-[var(--bg-surface-muted)]"
          >
            <X className="h-4 w-4" />
          </button>
        </div>

        <div className="mt-4 space-y-4 text-xs">
          {/* 步骤 1：下载标准模板 */}
          <div className="rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-surface-muted)]/40 p-3.5">
            <div className="font-semibold text-[var(--text-primary)]">第一步：下载标准多工作表模板</div>
            <div className="mt-2 flex flex-wrap items-center gap-2.5">
              <select
                value={tplId}
                onChange={(e) => setTplId(e.target.value as ProjectTemplateId)}
                className="h-8 rounded-md border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-2.5 text-xs outline-none focus:border-[var(--accent-primary)]"
              >
                {TEMPLATE_DOWNLOAD_OPTIONS.map((opt) => (
                  <option key={opt.id} value={opt.id}>
                    {opt.label}
                  </option>
                ))}
              </select>
              <button
                type="button"
                onClick={handleDownloadTemplate}
                className="inline-flex h-8 items-center gap-1.5 rounded-md border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-3 font-medium text-[var(--text-primary)] hover:border-[var(--accent-primary)]"
              >
                <Download className="h-3.5 w-3.5 text-[var(--accent-primary)]" />
                <span>下载标准 Excel 模板</span>
              </button>
            </div>
          </div>

          {/* 步骤 2：上传并预校验 */}
          <div className="rounded-lg border border-[var(--border-subtle)] p-3.5 space-y-3">
            <div className="font-semibold text-[var(--text-primary)]">第二步：上传工作簿并逐表校验</div>
            <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
              <label className="block">
                <span className="text-[var(--text-secondary)]">覆盖工程编号（留空则读取工作簿内配置）</span>
                <input
                  type="text"
                  value={projectId}
                  onChange={(e) => {
                    setProjectId(e.target.value)
                    setReport(null)
                  }}
                  placeholder="例如：south_retail_2027"
                  className="mt-1 h-8 w-full rounded-md border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-2.5 outline-none focus:border-[var(--accent-primary)]"
                />
              </label>
              <label className="block">
                <span className="text-[var(--text-secondary)]">业务说明（可选）</span>
                <input
                  type="text"
                  value={description}
                  onChange={(e) => {
                    setDescription(e.target.value)
                    setReport(null)
                  }}
                  placeholder="例如：华南商贸分销补货规划"
                  className="mt-1 h-8 w-full rounded-md border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-2.5 outline-none focus:border-[var(--accent-primary)]"
                />
              </label>
            </div>

            <div className="flex flex-wrap items-center justify-between gap-3">
              <label className="inline-flex cursor-pointer items-center gap-2 rounded-md border border-dashed border-[var(--border-subtle)] px-3 py-1.5 hover:border-[var(--accent-primary)]">
                <Upload className="h-3.5 w-3.5 text-[var(--accent-primary)]" />
                <span className="text-[var(--text-secondary)]">
                  {selectedFile ? selectedFile.name : '选择填写完成的 .xlsx 工作簿'}
                </span>
                <input
                  type="file"
                  accept=".xlsx"
                  className="hidden"
                  onChange={(e) => {
                    setSelectedFile(e.target.files?.[0] ?? null)
                    setReport(null)
                  }}
                />
              </label>
              <button
                type="button"
                disabled={!selectedFile || checking}
                onClick={() => void handleValidate()}
                className="inline-flex h-8 items-center gap-1.5 rounded-md bg-[var(--accent-primary)] px-4 font-medium text-white hover:opacity-90 disabled:opacity-50"
              >
                <Play className="h-3.5 w-3.5" />
                <span>{checking ? '正在校验...' : '上传并逐表校验'}</span>
              </button>
            </div>
          </div>

          {/* 步骤 3：校验结果展示与一键建库 */}
          {report && (
            <div className="rounded-lg border border-[var(--border-subtle)] p-3.5 space-y-3">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex items-center gap-2">
                  {report.valid ? (
                    <CheckCircle2 className="h-4 w-4 text-emerald-600" />
                  ) : (
                    <AlertTriangle className="h-4 w-4 text-rose-600" />
                  )}
                  <span className="font-semibold text-[var(--text-primary)]">
                    {report.valid
                      ? `校验全部通过：工程「${report.summary.project_id}」`
                      : `发现 ${report.total_errors} 处校验异常，请修正后重新校验`}
                  </span>
                </div>
                <span className="text-[11px] text-[var(--text-muted)]">
                  {report.summary.sites_count} 站点（{report.summary.factories_count} 厂 /{' '}
                  {report.summary.dcs_count} 仓 / {report.summary.customers_count} 客）·{' '}
                  {report.summary.products_count} 物料 · {report.summary.orders_count} 订单
                </span>
              </div>

              {report.cross_table_errors.length > 0 && (
                <div className="rounded-md border border-rose-500/40 bg-rose-500/10 p-2.5 text-[11px] text-rose-700 space-y-1">
                  <div className="font-semibold">跨表关联与工程信息异常：</div>
                  {report.cross_table_errors.map((err, idx) => (
                    <div key={idx}>• {err}</div>
                  ))}
                </div>
              )}

              <div className="max-h-56 overflow-y-auto rounded-md border border-[var(--border-subtle)]">
                <table className="w-full border-collapse text-left text-[11px]">
                  <thead className="bg-[var(--bg-surface-muted)] text-[var(--text-secondary)]">
                    <tr>
                      <th className="px-2.5 py-1.5 font-medium">业务主数据表</th>
                      <th className="px-2.5 py-1.5 font-medium">要求</th>
                      <th className="px-2.5 py-1.5 text-right font-medium">行数</th>
                      <th className="px-2.5 py-1.5 font-medium">状态</th>
                      <th className="px-2.5 py-1.5 font-medium">异常说明</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-[var(--border-subtle)]">
                    {report.sheet_reports.map((sr) => (
                      <tr key={sr.table_name}>
                        <td className="px-2.5 py-1.5 font-medium text-[var(--text-primary)]">
                          {sr.label_zh}
                        </td>
                        <td className="px-2.5 py-1.5 text-[var(--text-muted)]">
                          {sr.required ? '核心必填' : '按需选填'}
                        </td>
                        <td className="num px-2.5 py-1.5 text-right">{sr.row_count}</td>
                        <td className="px-2.5 py-1.5">
                          <span
                            className={`inline-block rounded-full px-2 py-0.5 text-[10px] font-medium ${
                              sr.status === 'OK'
                                ? 'bg-emerald-500/10 text-emerald-600'
                                : sr.status === 'EMPTY'
                                  ? 'bg-[var(--bg-surface-muted)] text-[var(--text-muted)]'
                                  : 'bg-rose-500/15 text-rose-600'
                            }`}
                          >
                            {sr.status === 'OK' ? '通过' : sr.status === 'EMPTY' ? '空表跳过' : '有错误'}
                          </span>
                        </td>
                        <td className="px-2.5 py-1.5 text-rose-600">
                          {sr.errors.length > 0 ? sr.errors.slice(0, 2).join('；') : '-'}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>

              <div className="flex justify-end gap-2 pt-1">
                <button
                  type="button"
                  onClick={() => setExcelImportModalOpen(false)}
                  className="h-8 rounded-md border border-[var(--border-subtle)] px-3 font-medium text-[var(--text-secondary)] hover:bg-[var(--bg-surface-muted)]"
                >
                  关闭
                </button>
                <button
                  type="button"
                  disabled={!report.valid || committing}
                  onClick={() => void handleCommit()}
                  className="h-8 rounded-md bg-emerald-600 px-4 font-medium text-white hover:bg-emerald-700 disabled:opacity-50"
                >
                  {committing ? '正在建库...' : '校验通过 · 一键建库并进入'}
                </button>
              </div>
            </div>
          )}
        </div>
      </div>
    </div>
  )
}
