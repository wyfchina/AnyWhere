import { Upload, X } from 'lucide-react'
import { useState } from 'react'
import { apiClient } from '../api/client'
import { useWorkspaceStore } from '../store/workspaceStore'

interface ImportAlxModalProps {
  onSuccess: (newRunId: string) => void
}

export function ImportAlxModal({ onSuccess }: ImportAlxModalProps) {
  const { importAlxTarget, setImportAlxTarget, pushToast } = useWorkspaceStore()
  const [files, setFiles] = useState<File[]>([])
  const [uploading, setUploading] = useState(false)

  if (!importAlxTarget) return null

  const handleUpload = async () => {
    if (files.length === 0) {
      pushToast('error', '请选择至少一个 ALX .xlsx 或 .zip 文件')
      return
    }
    setUploading(true)
    try {
      const res = await apiClient.importAlxResults(
        importAlxTarget.projectId,
        importAlxTarget.scenarioId,
        files,
      )
      pushToast(
        'success',
        `已解析 ${res.parsed_files.length} 张导出表，识别 ${res.capabilities.length} 项能力`,
      )
      setFiles([])
      setImportAlxTarget(null)
      onSuccess(res.run_id)
    } catch (err) {
      pushToast('error', err instanceof Error ? err.message : '回传解析失败')
    } finally {
      setUploading(false)
    }
  }

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4 backdrop-blur-[1px]">
      <div className="surface-card w-full max-w-md p-5">
        <div className="flex items-center justify-between border-b border-[var(--border-subtle)] pb-3">
          <div>
            <h2 className="text-base font-semibold">回传 anyLogistix 实跑结果</h2>
            <p className="mt-0.5 text-xs text-[var(--text-muted)]">
              目标场景：<span className="font-medium text-[var(--text-primary)]">{importAlxTarget.scenarioId}</span>
            </p>
          </div>
          <button
            type="button"
            onClick={() => setImportAlxTarget(null)}
            className="rounded-md p-1 text-[var(--text-muted)] hover:bg-[var(--bg-surface-muted)]"
          >
            <X className="h-4 w-4" />
          </button>
        </div>

        <div className="mt-4 space-y-3 text-xs">
          <label className="flex cursor-pointer flex-col items-center justify-center rounded-lg border border-dashed border-[var(--border-strong)] bg-[var(--bg-canvas)] p-6 text-center hover:border-[var(--accent-primary)]">
            <Upload className="h-6 w-6 text-[var(--accent-primary)]" />
            <span className="mt-2 font-medium text-[var(--text-primary)]">
              选择多个 ALX 导出 .xlsx 工作簿或打包 .zip
            </span>
            <span className="mt-1 text-[11px] text-[var(--text-muted)]">
              支持 8–26 张表不对称稀疏集合，自动识别中英文列头并生成能力矩阵
            </span>
            <input
              type="file"
              multiple
              accept=".xlsx,.zip"
              className="hidden"
              onChange={(e) => setFiles(Array.from(e.target.files ?? []))}
            />
          </label>

          {files.length > 0 && (
            <div className="rounded-md bg-[var(--bg-surface-muted)] p-2.5 text-[11px] text-[var(--text-secondary)]">
              已选择 {files.length} 个文件：{files.map((f) => f.name).slice(0, 4).join('、')}
              {files.length > 4 ? ` 等 ${files.length} 个` : ''}
            </div>
          )}

          <div className="flex justify-end gap-2 border-t border-[var(--border-subtle)] pt-3">
            <button
              type="button"
              onClick={() => setImportAlxTarget(null)}
              className="h-8 rounded-md border border-[var(--border-subtle)] px-3.5 font-medium text-[var(--text-secondary)]"
            >
              取消
            </button>
            <button
              type="button"
              disabled={uploading || files.length === 0}
              onClick={handleUpload}
              className="h-8 rounded-md bg-[var(--accent-primary)] px-4 font-medium text-white hover:bg-[var(--accent-primary-hover)] disabled:opacity-50"
            >
              {uploading ? '正在解析入库...' : '解析并入库'}
            </button>
          </div>
        </div>
      </div>
    </div>
  )
}
