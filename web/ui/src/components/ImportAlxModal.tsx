import { FolderSearch, RefreshCw, Upload, X } from 'lucide-react'
import { useEffect, useState } from 'react'
import { apiClient } from '../api/client'
import type { AlxOutputDirItem } from '../api/types'
import { useWorkspaceStore } from '../store/workspaceStore'

interface ImportAlxModalProps {
  onSuccess: (newRunIds: string[]) => void
}

export function ImportAlxModal({ onSuccess }: ImportAlxModalProps) {
  const { importAlxTarget, setImportAlxTarget, pushToast } = useWorkspaceStore()
  const [mode, setMode] = useState<'scan' | 'upload'>('scan')
  const [files, setFiles] = useState<File[]>([])
  const [uploading, setUploading] = useState(false)

  const [dirs, setDirs] = useState<AlxOutputDirItem[]>([])
  const [defaultRoot, setDefaultRoot] = useState('')
  const [dirPath, setDirPath] = useState('')
  const [loadingDirs, setLoadingDirs] = useState(false)
  const [scanning, setScanning] = useState(false)

  const loadDirs = async (projectId: string) => {
    setLoadingDirs(true)
    try {
      const res = await apiClient.listAlxOutputDirs(projectId)
      setDirs(res.directories)
      setDefaultRoot(res.default_root)
      if (res.directories.length > 0) {
        const matched = res.directories.find(
          (d) => d.suggested_scenario_id === importAlxTarget?.scenarioId,
        )
        setDirPath(matched?.path ?? res.directories[0].path)
      }
    } catch {
      setDirs([])
    } finally {
      setLoadingDirs(false)
    }
  }

  useEffect(() => {
    if (!importAlxTarget) return
    setDirPath('')
    void loadDirs(importAlxTarget.projectId)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [importAlxTarget?.projectId, importAlxTarget?.scenarioId])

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
      onSuccess([res.run_id])
    } catch (err) {
      pushToast('error', err instanceof Error ? err.message : '回传解析失败')
    } finally {
      setUploading(false)
    }
  }

  const handleScanDir = async (scanAll: boolean) => {
    setScanning(true)
    try {
      const target = scanAll ? defaultRoot || dirPath : dirPath
      const res = await apiClient.scanAlxDir(
        importAlxTarget.projectId,
        importAlxTarget.scenarioId,
        { dir_path: target || undefined, scan_all_subdirs: scanAll },
      )
      const rids = res.imported_runs.map((r) => r.run_id)
      pushToast(
        'success',
        scanAll
          ? `已批量扫描入库 ${res.imported_count} 组 ALX 实跑结果`
          : `已扫描入库 ${res.parsed_files.length} 张表（${res.capabilities.length} 项能力）`,
      )
      setImportAlxTarget(null)
      onSuccess(rids)
    } catch (err) {
      pushToast('error', err instanceof Error ? err.message : '扫描目录失败')
    } finally {
      setScanning(false)
    }
  }

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4 backdrop-blur-[1px]">
      <div className="surface-card w-full max-w-lg p-5">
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

        {/* 模式切换 Tab */}
        <div className="mt-3 inline-flex rounded-lg bg-[var(--bg-surface-muted)] p-1 text-xs">
          <button
            type="button"
            onClick={() => setMode('scan')}
            className={`inline-flex items-center gap-1.5 rounded-md px-3 py-1 font-medium transition-colors ${
              mode === 'scan'
                ? 'bg-[var(--bg-surface)] text-[var(--text-primary)] shadow-xs'
                : 'text-[var(--text-muted)]'
            }`}
          >
            <FolderSearch className="h-3.5 w-3.5" />
            本地结果目录一键扫描
          </button>
          <button
            type="button"
            onClick={() => setMode('upload')}
            className={`inline-flex items-center gap-1.5 rounded-md px-3 py-1 font-medium transition-colors ${
              mode === 'upload'
                ? 'bg-[var(--bg-surface)] text-[var(--text-primary)] shadow-xs'
                : 'text-[var(--text-muted)]'
            }`}
          >
            <Upload className="h-3.5 w-3.5" />
            手动上传 .xlsx / .zip
          </button>
        </div>

        {mode === 'scan' ? (
          <div className="mt-4 space-y-3 text-xs">
            <div className="flex items-center justify-between">
              <span className="font-medium text-[var(--text-secondary)]">
                自动发现本地 ALX 输出文件夹（点击填入）
              </span>
              <button
                type="button"
                onClick={() => loadDirs(importAlxTarget.projectId)}
                disabled={loadingDirs}
                className="inline-flex items-center gap-1 text-[11px] text-[var(--accent-primary)] hover:underline"
              >
                <RefreshCw className={`h-3 w-3 ${loadingDirs ? 'animate-spin' : ''}`} />
                刷新目录
              </button>
            </div>

            {dirs.length > 0 ? (
              <div className="max-h-36 space-y-1.5 overflow-y-auto pr-0.5">
                {dirs.map((d) => {
                  const selected = dirPath === d.path
                  return (
                    <button
                      key={d.path}
                      type="button"
                      onClick={() => setDirPath(d.path)}
                      className={`flex w-full items-center justify-between rounded-md border px-2.5 py-2 text-left transition-colors ${
                        selected
                          ? 'border-[var(--accent-primary)] bg-[var(--accent-primary-soft)]'
                          : 'border-[var(--border-subtle)] bg-[var(--bg-canvas)] hover:border-[var(--border-strong)]'
                      }`}
                    >
                      <div className="min-w-0">
                        <div className="flex items-center gap-2">
                          <span className="mono font-semibold text-[var(--text-primary)]">
                            {d.folder_name}
                          </span>
                          <span className="rounded bg-[var(--bg-surface-muted)] px-1.5 py-0.5 text-[10px] text-[var(--text-muted)]">
                            {d.xlsx_count} 张表
                          </span>
                        </div>
                        <div className="mt-0.5 truncate text-[10px] text-[var(--text-muted)]">
                          {d.rel_path}
                        </div>
                      </div>
                      <span className="ml-2 shrink-0 text-[10px] text-[var(--accent-primary)]">
                        → {d.suggested_scenario_id}
                      </span>
                    </button>
                  )
                })}
              </div>
            ) : (
              <div className="rounded-md border border-dashed border-[var(--border-subtle)] p-3 text-center text-[11px] text-[var(--text-muted)]">
                未在默认目录检测到子文件夹（可将 ALX 导出结果放到 {defaultRoot || 'output/alx/<案例>/outputs/sim/'} 下，或直接在下方粘贴路径）
              </div>
            )}

            <label className="block space-y-1">
              <span className="text-[11px] text-[var(--text-muted)]">
                或直接输入 / 粘贴本机 ALX 导出目录路径
              </span>
              <input
                type="text"
                value={dirPath}
                onChange={(e) => setDirPath(e.target.value)}
                placeholder={defaultRoot || 'C:\\AI\\Anylo\\output\\alx\\...'}
                className="mono h-8 w-full rounded-md border border-[var(--border-subtle)] bg-[var(--bg-canvas)] px-2.5 text-[11px] outline-none focus:border-[var(--accent-primary)]"
              />
            </label>

            <div className="flex flex-wrap justify-end gap-2 border-t border-[var(--border-subtle)] pt-3">
              <button
                type="button"
                onClick={() => setImportAlxTarget(null)}
                className="h-8 rounded-md border border-[var(--border-subtle)] px-3 font-medium text-[var(--text-secondary)]"
              >
                取消
              </button>
              <button
                type="button"
                disabled={scanning || (!defaultRoot && !dirPath)}
                onClick={() => handleScanDir(true)}
                className="h-8 rounded-md border border-[var(--accent-primary)] px-3 font-medium text-[var(--accent-primary)] hover:bg-[var(--accent-primary-soft)] disabled:opacity-50"
              >
                批量扫描全部子目录
              </button>
              <button
                type="button"
                disabled={scanning || !dirPath}
                onClick={() => handleScanDir(false)}
                className="h-8 rounded-md bg-[var(--accent-primary)] px-4 font-medium text-white hover:bg-[var(--accent-primary-hover)] disabled:opacity-50"
              >
                {scanning ? '正在扫描入库...' : '扫描所选目录入库'}
              </button>
            </div>
          </div>
        ) : (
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
        )}
      </div>
    </div>
  )
}
