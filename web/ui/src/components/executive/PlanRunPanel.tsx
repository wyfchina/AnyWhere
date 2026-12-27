import { Play, RefreshCw, Trash2 } from 'lucide-react'
import type {
  HeadlessBatchDetailResponse,
  HeadlessJobItem,
  TradeoffPreset,
} from '../../api/types'
import { JOB_STATUS_TEXT, formatDays, formatMoney, formatRatio, friendlyErrorText } from './executiveLabels'
import type { ExecutiveMode, PlanDraft } from './executiveState'
import { TechDetails } from './TechDetails'

/** 三向经营权衡预设的必填数值槽位中文名（展示层映射；取值合法性由后端判定）。 */
const PRESET_PARAM_LABEL: Record<string, string> = {
  wacc_annual_rate: '库存资金成本年化率（须大于 0）',
  min_service_level: '服务水平下限（0–1 之间）',
}

/**
 * 任务编号 → 前台中文短标签（只做呈现映射）。
 *
 * 后端任务编号形如 `JOB_fde2…`；前台只显示「任务 fde2…」，完整编号进
 * 「查看技术细节」与按钮 title，便于现场定位但不裸露技术前缀。
 */
function jobLabel(jobId: string): string {
  const text = String(jobId ?? '')
  const matched = text.match(/^JOB_(.+)$/i)
  return matched ? `任务 ${matched[1].slice(0, 8)}` : `任务 ${text.slice(0, 8)}`
}

export interface PlanRunPanelProps {
  mode: ExecutiveMode
  presets: TradeoffPreset[]
  selectedPresetIds: string[]
  onTogglePreset: (presetId: string) => void
  presetParams: Record<string, string>
  onPresetParamChange: (name: string, value: string) => void
  periodDays: string
  onPeriodDaysChange: (value: string) => void
  numPeriods: string
  onNumPeriodsChange: (value: string) => void
  startDate: string
  onStartDateChange: (value: string) => void
  plans: PlanDraft[]
  batch: HeadlessBatchDetailResponse | null
  existingJobs: HeadlessJobItem[]
  busy: { batch: boolean; stress: boolean; jobs: boolean }
  stressReplications: string
  onStressReplicationsChange: (value: string) => void
  stressWithDisruptions: boolean
  onStressWithDisruptionsChange: (value: boolean) => void
  onLaunchBatch: () => void
  onRefreshJobs: () => void
  onAddExistingJob: (jobId: string) => void
  onRemovePlan: (key: string) => void
  onPlanLabelChange: (key: string, label: string) => void
  onStartStress: (key: string) => void
}

export function PlanRunPanel({
  mode,
  presets,
  selectedPresetIds,
  onTogglePreset,
  presetParams,
  onPresetParamChange,
  periodDays,
  onPeriodDaysChange,
  numPeriods,
  onNumPeriodsChange,
  startDate,
  onStartDateChange,
  plans,
  batch,
  existingJobs,
  busy,
  stressReplications,
  onStressReplicationsChange,
  stressWithDisruptions,
  onStressWithDisruptionsChange,
  onLaunchBatch,
  onRefreshJobs,
  onAddExistingJob,
  onRemovePlan,
  onPlanLabelChange,
  onStartStress,
}: PlanRunPanelProps) {
  const solvedJobs = existingJobs.filter(
    (job) => job.job_type === 'NO_SOLVE' && job.status === 'SUCCEEDED',
  )
  // 后端一次性物化三向预设（缺任一必填数值即拒绝），因此这里列出全部预设的必填槽位。
  const requiredParams = Array.from(
    new Set(presets.flatMap((preset) => preset.required_params)),
  )

  return (
    <section className="surface-card p-4">
      <h3 className="text-sm font-semibold text-[var(--text-primary)]">
        ② 方案生成与一键压测
      </h3>
      <p className="mt-0.5 text-xs text-[var(--text-muted)]">
        {mode === 'official'
          ? '正式模式：批跑会带「已确认假设集版本」作为公共商业假设底座；假设集未确认时系统会直接拦住。'
          : '沙盘模式：批跑不带台账底座（台账只用于后面的沙盘缺口与草稿质询），结果一律标注草稿态。'}
      </p>

      {/* 三向经营权衡预设 */}
      <div className="mt-3">
        <div className="text-xs font-medium text-[var(--text-primary)]">三向经营权衡预设</div>
        <div className="mt-2 grid gap-2 md:grid-cols-3">
          {presets.map((preset) => (
            <label
              key={preset.preset_id}
              className="flex items-start gap-2 rounded-[var(--radius-sm)] border border-[var(--border-subtle)] p-2 text-xs"
            >
              <input
                type="checkbox"
                className="mt-0.5"
                checked={selectedPresetIds.includes(preset.preset_id)}
                onChange={() => onTogglePreset(preset.preset_id)}
              />
              <span>
                <span className="font-medium text-[var(--text-primary)]">{preset.label}</span>
                <span className="mt-0.5 block text-[11px] text-[var(--text-muted)]">
                  {preset.intent}
                </span>
              </span>
            </label>
          ))}
        </div>
        {requiredParams.length > 0 ? (
          <div className="mt-2 grid gap-2 md:grid-cols-2">
            {requiredParams.map((name) => (
              <label key={name} className="text-xs text-[var(--text-secondary)]">
                {PRESET_PARAM_LABEL[name] ?? '预设必填参数'}
                <input
                  className="mt-1 w-full rounded-[var(--radius-sm)] border border-[var(--border-subtle)] px-2 py-1 text-xs"
                  value={presetParams[name] ?? ''}
                  onChange={(event) => onPresetParamChange(name, event.target.value)}
                />
              </label>
            ))}
          </div>
        ) : null}
        <p className="mt-2 text-[11px] text-[var(--text-muted)]">
          提示：预设由后端一次性物化，三向预设的必填数值都需要给出（未勾选的预设不会参与批跑）；「交付韧性优先」允许缺货，若工程数据没有给出缺货惩罚成本，任务会失败并写明原因。
        </p>
        <div className="mt-3">
          <div className="text-xs font-medium text-[var(--text-primary)]">计划期口径</div>
          <div className="mt-2 grid gap-2 md:grid-cols-3">
            <label className="text-xs text-[var(--text-secondary)]">
              计划起点（日期）
              <input
                className="mt-1 w-full rounded-[var(--radius-sm)] border border-[var(--border-subtle)] px-2 py-1 text-xs"
                placeholder="例如 2027-01-04"
                value={startDate}
                onChange={(event) => onStartDateChange(event.target.value)}
              />
            </label>
            <label className="text-xs text-[var(--text-secondary)]">
              每期天数
              <input
                className="mt-1 w-full rounded-[var(--radius-sm)] border border-[var(--border-subtle)] px-2 py-1 text-xs"
                value={periodDays}
                onChange={(event) => onPeriodDaysChange(event.target.value)}
              />
            </label>
            <label className="text-xs text-[var(--text-secondary)]">
              计划期数
              <input
                className="mt-1 w-full rounded-[var(--radius-sm)] border border-[var(--border-subtle)] px-2 py-1 text-xs"
                value={numPeriods}
                onChange={(event) => onNumPeriodsChange(event.target.value)}
              />
            </label>
          </div>
          <p className="mt-2 text-[11px] text-[var(--text-muted)]">
            默认按工程声明的计划周期填好（每期 30 天）；需求交期超出计划期时后端会拦下并写明原因，不会静默截断。
          </p>
        </div>
        <div className="mt-2 flex flex-wrap items-center gap-2">
          <button
            type="button"
            onClick={onLaunchBatch}
            disabled={busy.batch || selectedPresetIds.length === 0}
            className="inline-flex items-center gap-1 rounded-[var(--radius-sm)] bg-[var(--accent-primary)] px-3 py-1.5 text-xs text-white hover:bg-[var(--accent-primary-hover)] disabled:opacity-50"
          >
            <Play className="h-3 w-3" />
            {busy.batch ? '批跑发起中…' : '按所选预设发起批跑'}
          </button>
          <span className="text-[11px] text-[var(--text-muted)]">
            至少勾选一个预设；系统会真实排队求解并回填进度。
          </span>
        </div>
      </div>

      {/* 批跑进度 */}
      {batch ? (
        <div className="mt-3 rounded-[var(--radius-sm)] bg-[var(--bg-surface-muted)] p-3 text-xs">
          <div className="font-medium text-[var(--text-primary)]">
            批跑进度：已完成 {batch.progress.succeeded} / 共 {batch.progress.total} 个方案
          </div>
          <ul className="mt-1.5 space-y-1 text-[var(--text-secondary)]">
            {batch.items.map((item) => (
              <li key={item.job_id}>
                方案 {item.sequence ?? '—'}：{JOB_STATUS_TEXT[item.status] ?? item.status}
                {item.error_message ? `（${friendlyErrorText(item.error_message)}）` : ''}
              </li>
            ))}
          </ul>
          {batch.pareto.recommended_job_id ? (
            <div className="mt-1.5 text-[var(--text-secondary)]">
              系统推荐的折中方案已标出（成本更低且服务水平更高的一组）。
            </div>
          ) : null}
          <TechDetails>
            <div>批处理编号：{String(batch.batch.batch_id ?? '')}</div>
            <div>各状态计数：{JSON.stringify(batch.progress.by_status)}</div>
            {batch.items
              .filter((item) => Boolean(item.error_message))
              .map((item) => (
                <div key={`${item.job_id}-raw`} className="whitespace-pre-wrap break-words">
                  方案 {item.sequence ?? '—'} 原始报错：{item.error_message}
                </div>
              ))}
          </TechDetails>
        </div>
      ) : null}

      {/* 既有已解任务 */}
      <div className="mt-4">
        <div className="flex items-center justify-between">
          <div className="text-xs font-medium text-[var(--text-primary)]">
            或选择既有已解方案加入对比
          </div>
          <button
            type="button"
            onClick={onRefreshJobs}
            disabled={busy.jobs}
            className="inline-flex items-center gap-1 rounded-[var(--radius-sm)] border border-[var(--border-subtle)] px-2 py-1 text-[11px] text-[var(--text-secondary)] hover:bg-[var(--bg-surface-hover)] disabled:opacity-50"
          >
            <RefreshCw className="h-3 w-3" />
            {busy.jobs ? '刷新中…' : '刷新任务列表'}
          </button>
        </div>
        {solvedJobs.length === 0 ? (
          <div className="mt-1 text-[11px] text-[var(--text-muted)]">
            当前没有已解的网络优化方案；可以先发起批跑。
          </div>
        ) : (
          <div className="mt-2 flex flex-wrap gap-2">
            {solvedJobs.slice(0, 12).map((job) => (
              <button
                key={job.job_id}
                type="button"
                onClick={() => onAddExistingJob(job.job_id)}
                title={String(job.job_id)}
                className="rounded-[var(--radius-sm)] border border-[var(--border-subtle)] px-2 py-1 text-[11px] text-[var(--text-secondary)] hover:bg-[var(--bg-surface-hover)]"
              >
                加入对比（{jobLabel(job.job_id)}）
              </button>
            ))}
          </div>
        )}
      </div>

      {/* 方案列表 + 压测 */}
      <div className="mt-4">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="text-xs font-medium text-[var(--text-primary)]">
            参与对比的方案（{plans.length} 套）
          </div>
          <div className="flex flex-wrap items-center gap-3">
            <label className="text-[11px] text-[var(--text-secondary)]">
              压测复制次数
              <input
                className="ml-2 w-16 rounded-[var(--radius-sm)] border border-[var(--border-subtle)] px-1.5 py-1 text-xs"
                value={stressReplications}
                onChange={(event) => onStressReplicationsChange(event.target.value)}
              />
            </label>
            <label className="flex items-center gap-1 text-[11px] text-[var(--text-secondary)]">
              <input
                type="checkbox"
                checked={stressWithDisruptions}
                onChange={(event) => onStressWithDisruptionsChange(event.target.checked)}
              />
              压测包含中断事件
            </label>
          </div>
        </div>
        {plans.length === 0 ? (
          <div className="mt-1 text-[11px] text-[var(--text-muted)]">
            还没有方案：发起批跑或加入既有已解方案后，这里会列出每套方案与压测入口。
          </div>
        ) : (
          <div className="mt-2 overflow-x-auto">
            <table className="w-full text-left text-xs">
              <thead className="text-[var(--text-muted)]">
                <tr>
                  <th className="py-1 pr-2">方案名称</th>
                  <th className="py-1 pr-2">网络优化</th>
                  <th className="py-1 pr-2">目标值 / 服务水平</th>
                  <th className="py-1 pr-2">交付压测</th>
                  <th className="py-1 pr-2">准时交付率 P10 / P50 / P90</th>
                  <th className="py-1 pr-2">恢复时间 P90</th>
                  <th className="py-1" />
                </tr>
              </thead>
              <tbody>
                {plans.map((plan) => (
                  <tr key={plan.key} className="border-t border-[var(--border-subtle)]">
                    <td className="py-1 pr-2">
                      <input
                        className="w-32 rounded-[var(--radius-sm)] border border-[var(--border-subtle)] px-1.5 py-1"
                        value={plan.label}
                        onChange={(event) => onPlanLabelChange(plan.key, event.target.value)}
                      />
                    </td>
                    <td className="py-1 pr-2">
                      {JOB_STATUS_TEXT[plan.noStatus] ?? plan.noStatus}
                      {plan.errorText ? (
                        <div className="text-[11px] text-[var(--danger)]">
                          {friendlyErrorText(plan.errorText)}
                        </div>
                      ) : null}
                      {plan.errorText ? (
                        <div className="mt-0.5">
                          <TechDetails>
                            <div className="whitespace-pre-wrap break-words">{plan.errorText}</div>
                          </TechDetails>
                        </div>
                      ) : null}
                    </td>
                    <td className="py-1 pr-2">
                      {plan.objectiveTotal === null ? '—' : formatMoney(plan.objectiveTotal)}
                      {' / '}
                      {plan.serviceLevel === null ? '—' : formatRatio(plan.serviceLevel)}
                    </td>
                    <td className="py-1 pr-2">
                      {plan.desJobId ? (
                        <span>{JOB_STATUS_TEXT[plan.desStatus ?? ''] ?? plan.desStatus}</span>
                      ) : (
                        <button
                          type="button"
                          onClick={() => onStartStress(plan.key)}
                          disabled={busy.stress || plan.noStatus !== 'SUCCEEDED'}
                          className="rounded-[var(--radius-sm)] border border-[var(--border-subtle)] px-2 py-1 text-[11px] text-[var(--text-secondary)] hover:bg-[var(--bg-surface-hover)] disabled:opacity-50"
                        >
                          一键压测
                        </button>
                      )}
                    </td>
                    <td className="py-1 pr-2">
                      {plan.otif
                        ? `${formatRatio(plan.otif.p10)} / ${formatRatio(plan.otif.p50)} / ${formatRatio(plan.otif.p90)}`
                        : '未压测'}
                    </td>
                    <td className="py-1 pr-2">
                      {plan.ttr ? formatDays(plan.ttr.p90) : '未压测'}
                    </td>
                    <td className="py-1">
                      <button
                        type="button"
                        aria-label="移出对比"
                        className="text-[var(--text-muted)] hover:text-[var(--danger)]"
                        onClick={() => onRemovePlan(plan.key)}
                      >
                        <Trash2 className="h-3.5 w-3.5" />
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
        {plans.length > 0 ? (
          <TechDetails>
            {plans.map((plan) => (
              <div key={`${plan.key}-tech`}>
                {plan.label}：网络优化任务 {plan.noJobId}
                {plan.desJobId ? `；压测任务 ${plan.desJobId}` : '；未压测'}
              </div>
            ))}
          </TechDetails>
        ) : null}
      </div>
    </section>
  )
}
