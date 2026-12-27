/**
 * Phase 4 / 4.4：高管决策闭环编排（「改假设 → 确认版本 → 批跑/对比 → 一键压测 → 缺口 → 质询 → 简报」）。
 *
 * 边界：这里只做**编排 + 轮询 + 呈现**；校验、缺口、门禁、质询结论一律取后端返回，
 * 前端不重写任何判定逻辑，也不提供任何强制绕过入口。
 */
import { useEffect, useMemo, useState } from 'react'
import { ApiError, apiClient } from '../../api/client'
import type {
  AssumptionGateDecision,
  ExecutiveBriefResponse,
  ExecutiveReviewResponse,
  GapReportResponse,
  HeadlessBatchDetailResponse,
  HeadlessJobItem,
  HeadlessValidationReport,
  TradeoffPreset,
} from '../../api/types'
import { AssumptionLedgerPanel } from './AssumptionLedgerPanel'
import { DualGatePanel } from './DualGatePanel'
import { GapTradeoffPanel } from './GapTradeoffPanel'
import { GovernanceBriefPanel } from './GovernanceBriefPanel'
import { PlanRunPanel } from './PlanRunPanel'
import { TechDetails } from './TechDetails'
import { friendlyErrorText } from './executiveLabels'
import {
  buildAssumptionFrames,
  emptyLedgerDraft,
  framesToDraft,
  planSpecs,
  type ExecutiveMode,
  type LedgerDraft,
  type PlanDraft,
} from './executiveState'

export interface ExecutiveWorkspaceProps {
  projectId: string | undefined
  scenarios: Array<{ scenario_id: string; scenario_name?: string }>
  /** 工程声明的计划周期（用于预填「计划期口径」，不参与任何判定）。 */
  horizonStart?: string | null
  horizonWeeks?: number
}

function describeError(err: unknown): string {
  if (err instanceof ApiError) {
    return friendlyErrorText(err.message || `请求失败（状态码 ${err.status}）`)
  }
  if (err instanceof Error) return friendlyErrorText(err.message)
  return '请求失败'
}

/**
 * 原始后端报错全文：只收进「查看技术细节」折叠块，主界面一律显示中文业务提示。
 * 返回 null 表示没有可展示的技术原文（例如纯前端提示）。
 */
function describeErrorDetail(err: unknown): string | null {
  if (err instanceof ApiError) {
    const parts = [`状态码 ${err.status}`, err.message ?? '']
    if (err.detail !== undefined && err.detail !== null) {
      parts.push(typeof err.detail === 'string' ? err.detail : JSON.stringify(err.detail))
    }
    const text = parts.filter((part) => Boolean(part)).join('\n')
    return text || null
  }
  if (err instanceof Error) return err.message || null
  return null
}

/** 后端 422 校验报告（存在 ERROR 时后端在 detail.report 里给出逐条问题）。 */
function reportFromError(err: unknown): HeadlessValidationReport | null {
  if (!(err instanceof ApiError)) return null
  const detail = err.detail
  if (detail && typeof detail === 'object' && 'report' in detail) {
    const report = (detail as { report?: unknown }).report
    if (report && typeof report === 'object' && 'issues' in report) {
      return report as HeadlessValidationReport
    }
  }
  return null
}

function numberOrNull(value: unknown): number | null {
  return typeof value === 'number' && Number.isFinite(value) ? value : null
}

function bandOf(result: Record<string, unknown> | null, key: string): Record<string, unknown> | null {
  const summary = (result?.summary ?? {}) as Record<string, unknown>
  const band = summary[key]
  return band && typeof band === 'object' ? (band as Record<string, unknown>) : null
}

function otifFromResult(result: Record<string, unknown> | null): PlanDraft['otif'] {
  const band = bandOf(result, 'otif_band')
  if (!band) return null
  return {
    mean: numberOrNull(band.mean),
    p10: numberOrNull(band.p10),
    p50: numberOrNull(band.p50),
    p90: numberOrNull(band.p90),
  }
}

function ttrFromResult(result: Record<string, unknown> | null): PlanDraft['ttr'] {
  const band = bandOf(result, 'ttr_band')
  if (!band) return null
  return {
    p50: numberOrNull(band.p50_days),
    p90: numberOrNull(band.p90_days),
    max: numberOrNull(band.max_days),
    triggerRate: numberOrNull(band.trigger_rate),
  }
}

function noMetricsFromResult(result: Record<string, unknown> | null): {
  objectiveTotal: number | null
  serviceLevel: number | null
  solveStatus: string | null
} {
  const summary = (result?.summary ?? {}) as Record<string, unknown>
  const service = (summary.service ?? {}) as Record<string, unknown>
  return {
    objectiveTotal: numberOrNull(result?.objective_total),
    serviceLevel: numberOrNull(service.service_level),
    solveStatus: typeof result?.solve_status === 'string' ? result.solve_status : null,
  }
}

function applyBatchToPlan(plan: PlanDraft, detail: HeadlessBatchDetailResponse): PlanDraft {
  const item = detail.items.find((entry) => entry.job_id === plan.noJobId)
  if (!item) return plan
  const row = detail.comparison.find((entry) => entry.job_id === plan.noJobId)
  return {
    ...plan,
    noStatus: item.status,
    errorText: item.error_message ?? plan.errorText,
    objectiveTotal: row ? row.objective_total : plan.objectiveTotal,
    serviceLevel: row ? row.service_level : plan.serviceLevel,
    solveStatus: row ? row.solve_status : plan.solveStatus,
  }
}

const TERMINAL_JOB_STATUS = new Set(['SUCCEEDED', 'FAILED', 'CANCELLED', 'TIMED_OUT'])

export function ExecutiveWorkspace({
  projectId,
  scenarios,
  horizonStart,
  horizonWeeks,
}: ExecutiveWorkspaceProps) {
  const [mode, setMode] = useState<ExecutiveMode>('official')
  const [scenarioId, setScenarioId] = useState(scenarios[0]?.scenario_id ?? '')
  const [assumptionSetId, setAssumptionSetId] = useState('AS-EXEC-1')
  const [draft, setDraft] = useState<LedgerDraft>(() => emptyLedgerDraft())
  const [dirty, setDirty] = useState(false)
  const [report, setReport] = useState<HeadlessValidationReport | null>(null)
  const [gate, setGate] = useState<AssumptionGateDecision | null>(null)
  const [versionHash, setVersionHash] = useState<string | null>(null)
  const [siteOptions, setSiteOptions] = useState<string[]>([])

  const [presets, setPresets] = useState<TradeoffPreset[]>([])
  const [selectedPresetIds, setSelectedPresetIds] = useState<string[]>([])
  const [presetParams, setPresetParams] = useState<Record<string, string>>({})
  const [periodDays, setPeriodDays] = useState('30')
  const [numPeriods, setNumPeriods] = useState('2')
  const [startDate, setStartDate] = useState('')
  const [plans, setPlans] = useState<PlanDraft[]>([])
  const [planSeq, setPlanSeq] = useState(0)
  const [batchId, setBatchId] = useState<string | null>(null)
  const [batch, setBatch] = useState<HeadlessBatchDetailResponse | null>(null)
  const [existingJobs, setExistingJobs] = useState<HeadlessJobItem[]>([])
  const [stressReplications, setStressReplications] = useState('3')
  const [stressWithDisruptions, setStressWithDisruptions] = useState(true)

  const [baselinePlanId, setBaselinePlanId] = useState('')
  const [gap, setGap] = useState<GapReportResponse | null>(null)
  const [review, setReview] = useState<ExecutiveReviewResponse | null>(null)
  const [brief, setBrief] = useState<ExecutiveBriefResponse | null>(null)
  /** 最近一次网页版简报导出：导出核对包后仍保留，网页版下载入口不被覆盖。 */
  const [htmlBrief, setHtmlBrief] = useState<ExecutiveBriefResponse | null>(null)

  const [busy, setBusy] = useState({
    validate: false,
    save: false,
    load: false,
    confirm: false,
    batch: false,
    jobs: false,
    stress: false,
    gap: false,
    review: false,
    brief: false,
  })
  const [error, setErrorText] = useState<string | null>(null)
  const [errorDetail, setErrorDetail] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)

  /**
   * 统一错误入口：主界面只显示中文业务提示，原始后端报错全文收进「查看技术细节」。
   * 传字符串（前端提示 / 清空）时一并清掉上一条技术原文，避免展示陈旧报错。
   */
  const setError = (text: string | null, detail: string | null = null) => {
    setErrorText(text)
    setErrorDetail(detail)
  }

  /** 后端报错 → 中文业务提示 + 原始全文（折叠展示）。 */
  const reportError = (err: unknown) => {
    setError(describeError(err), describeErrorDetail(err))
  }

  // 情景默认值跟随外部列表（首次加载或切换工程后）
  useEffect(() => {
    if (!scenarioId && scenarios.length > 0) setScenarioId(scenarios[0].scenario_id)
  }, [scenarios, scenarioId])

  // 计划期口径预填：按工程声明的计划周期换算（每期 30 天），仅填默认值，判定仍由后端做
  useEffect(() => {
    const days = 30
    setPeriodDays(String(days))
    setStartDate(horizonStart ? String(horizonStart).slice(0, 10) : '')
    const weeks = Number(horizonWeeks)
    setNumPeriods(
      Number.isFinite(weeks) && weeks > 0 ? String(Math.max(1, Math.ceil((weeks * 7) / days))) : '2',
    )
  }, [horizonStart, horizonWeeks])

  // 三向经营权衡预设（后端描述 + 必填槽位），默认只勾选无必填数值的预设
  useEffect(() => {
    let cancelled = false
    void (async () => {
      try {
        const res = await apiClient.headlessTradeoffPresets()
        if (cancelled) return
        setPresets(res.presets)
        setSelectedPresetIds(
          res.presets.filter((preset) => preset.required_params.length === 0).map((p) => p.preset_id),
        )
      } catch (err) {
        if (!cancelled) reportError(err)
      }
    })()
    return () => {
      cancelled = true
    }
  }, [])

  // 站点下拉候选（只读预览；失败不阻断主流程）
  useEffect(() => {
    if (!projectId || !scenarioId) return
    let cancelled = false
    void (async () => {
      try {
        const res = await apiClient.getTablePreview(projectId, scenarioId, 'sites', 0, 200)
        if (cancelled) return
        setSiteOptions(
          res.rows.map((row) => String(row.site_id ?? '')).filter((value) => value !== ''),
        )
      } catch {
        // 站点候选只是输入辅助，取不到时留空即可
      }
    })()
    return () => {
      cancelled = true
    }
  }, [projectId, scenarioId])

  const activeBatch = useMemo(
    () =>
      batchId !== null &&
      (batch === null || batch.items.some((item) => !TERMINAL_JOB_STATUS.has(item.status))),
    [batchId, batch],
  )
  const pendingDesPlans = useMemo(
    () =>
      plans.filter(
        (plan) => plan.desJobId !== null && !TERMINAL_JOB_STATUS.has(plan.desStatus ?? 'QUEUED'),
      ),
    [plans],
  )

  // 任务轮询：批跑进度 + 一键压测（真实任务状态，不伪造进度）
  useEffect(() => {
    if (!activeBatch && pendingDesPlans.length === 0) return
    let cancelled = false
    const timer = setTimeout(() => {
      void (async () => {
        try {
          if (activeBatch && batchId) {
            const detail = await apiClient.headlessGetBatch(batchId)
            if (cancelled) return
            setBatch(detail)
            setPlans((prev) => prev.map((plan) => applyBatchToPlan(plan, detail)))
          }
          for (const plan of pendingDesPlans) {
            if (!plan.desJobId) continue
            const detail = await apiClient.headlessGetJob(plan.desJobId)
            if (cancelled) return
            const status = detail.job.status
            if (!TERMINAL_JOB_STATUS.has(status)) {
              setPlans((prev) =>
                prev.map((item) => (item.key === plan.key ? { ...item, desStatus: status } : item)),
              )
              continue
            }
            if (status === 'SUCCEEDED') {
              const resultRes = await apiClient.headlessGetJobResult(plan.desJobId)
              if (cancelled) return
              setPlans((prev) =>
                prev.map((item) =>
                  item.key === plan.key
                    ? {
                        ...item,
                        desStatus: status,
                        otif: otifFromResult(resultRes.result ?? null),
                        ttr: ttrFromResult(resultRes.result ?? null),
                        errorText: null,
                      }
                    : item,
                ),
              )
            } else {
              setPlans((prev) =>
                prev.map((item) =>
                  item.key === plan.key
                    ? {
                        ...item,
                        desStatus: status,
                        errorText: detail.job.error_message ?? '压测任务未成功完成',
                      }
                    : item,
                ),
              )
            }
          }
        } catch (err) {
          if (!cancelled) reportError(err)
        }
      })()
    }, 3000)
    return () => {
      cancelled = true
      clearTimeout(timer)
    }
  }, [activeBatch, batchId, pendingDesPlans])

  function requireScope(): { project_id: string; scenario_id: string } | null {
    if (!projectId) {
      setError('请先在顶部选择一个工程，再继续高管决策流程。')
      return null
    }
    if (!scenarioId) {
      setError('请先选择情景，再继续高管决策流程。')
      return null
    }
    return { project_id: projectId, scenario_id: scenarioId }
  }

  function ledgerFrames(scope: { project_id: string; scenario_id: string }) {
    return buildAssumptionFrames(draft, {
      project_id: scope.project_id,
      scenario_id: scope.scenario_id,
      assumption_set_id: assumptionSetId.trim(),
    })
  }

  function onDraftChange(next: LedgerDraft) {
    setDraft(next)
    setDirty(true)
  }

  async function handleValidate() {
    const scope = requireScope()
    if (!scope) return
    if (!assumptionSetId.trim()) {
      setError('请先填写假设集编码。')
      return
    }
    setBusy((prev) => ({ ...prev, validate: true }))
    setError(null)
    setNotice(null)
    try {
      const res = await apiClient.headlessValidateAssumptions({
        ...ledgerFrames(scope),
        project_id: scope.project_id,
        scenario_id: scope.scenario_id,
      })
      setReport(res.report)
      setVersionHash(res.version_hash)
      setNotice('台账校验通过（未写入工程库）。')
    } catch (err) {
      const failedReport = reportFromError(err)
      if (failedReport) setReport(failedReport)
      reportError(err)
    } finally {
      setBusy((prev) => ({ ...prev, validate: false }))
    }
  }

  async function handleSave() {
    const scope = requireScope()
    if (!scope) return
    if (!assumptionSetId.trim()) {
      setError('请先填写假设集编码。')
      return
    }
    setBusy((prev) => ({ ...prev, save: true }))
    setError(null)
    setNotice(null)
    try {
      const res = await apiClient.headlessSaveAssumptionSet(assumptionSetId.trim(), {
        ...ledgerFrames(scope),
        project_id: scope.project_id,
        scenario_id: scope.scenario_id,
      })
      setReport(res.report)
      setGate(res.gate)
      setVersionHash(res.gate.version_hash)
      setDirty(false)
      setNotice('台账已写入工程库；正式流程还需要点「确认假设集版本」。')
    } catch (err) {
      const failedReport = reportFromError(err)
      if (failedReport) setReport(failedReport)
      reportError(err)
    } finally {
      setBusy((prev) => ({ ...prev, save: false }))
    }
  }

  async function handleLoad() {
    const scope = requireScope()
    if (!scope) return
    setBusy((prev) => ({ ...prev, load: true }))
    setError(null)
    setNotice(null)
    try {
      const res = await apiClient.headlessLoadAssumptionSet(assumptionSetId.trim(), scope)
      setDraft(framesToDraft(res.frames))
      setGate(res.gate)
      setReport(res.gate.report)
      setVersionHash(res.version_hash)
      setDirty(false)
      setNotice('已读取工程库中保存的假设集版本。')
    } catch (err) {
      reportError(err)
    } finally {
      setBusy((prev) => ({ ...prev, load: false }))
    }
  }

  async function handleConfirm() {
    const scope = requireScope()
    if (!scope) return
    setBusy((prev) => ({ ...prev, confirm: true }))
    setError(null)
    setNotice(null)
    try {
      const res = await apiClient.headlessConfirmAssumptionSet(assumptionSetId.trim(), scope)
      setGate(res.gate)
      setNotice('假设集当前版本已确认，可以发起正式流程。')
    } catch (err) {
      const failedReport = reportFromError(err)
      if (failedReport) setReport(failedReport)
      reportError(err)
    } finally {
      setBusy((prev) => ({ ...prev, confirm: false }))
    }
  }

  async function handleLaunchBatch() {
    const scope = requireScope()
    if (!scope) return
    if (selectedPresetIds.length === 0) {
      setError('请至少勾选一个经营权衡预设。')
      return
    }
    const periodDaysValue = Number(periodDays)
    const numPeriodsValue = Number(numPeriods)
    if (!Number.isInteger(periodDaysValue) || periodDaysValue < 1) {
      setError('每期天数必须是不小于 1 的整数。')
      return
    }
    if (!Number.isInteger(numPeriodsValue) || numPeriodsValue < 1) {
      setError('计划期数必须是不小于 1 的整数。')
      return
    }
    setBusy((prev) => ({ ...prev, batch: true }))
    setError(null)
    setNotice(null)
    try {
      const params: Record<string, number> = {}
      for (const [name, raw] of Object.entries(presetParams)) {
        const value = Number(raw)
        if (raw.trim() !== '' && Number.isFinite(value)) params[name] = value
      }
      const presetRes = await apiClient.headlessTradeoffPresets(params)
      const wanted = new Set(selectedPresetIds.map((id) => `tradeoff_${id.toLowerCase()}`))
      const variants = presetRes.variants.filter((variant) => wanted.has(variant.variant_id))
      if (variants.length === 0) {
        setError('后端没有返回所选预设对应的批跑变体，请检查预设勾选。')
        return
      }
      const payload: Record<string, unknown> = {
        project_id: scope.project_id,
        scenario_id: scope.scenario_id,
        config: {
          time_limit_seconds: 60,
          period_days: periodDaysValue,
          num_periods: numPeriodsValue,
          ...(startDate.trim() ? { start_date: startDate.trim() } : {}),
        },
        variants,
      }
      if (mode === 'official') payload.assumption_set_id = assumptionSetId.trim()
      const res = await apiClient.headlessSubmitBatch(payload)
      const created: PlanDraft[] = res.jobs.map((jobId, index) => ({
        key: `plan-${jobId}`,
        planId: `plan-${planSeq + index + 1}`,
        label: `方案 ${planSeq + index + 1}`,
        noJobId: jobId,
        noStatus: 'QUEUED',
        desJobId: null,
        desStatus: null,
        solveStatus: null,
        objectiveTotal: null,
        serviceLevel: null,
        otif: null,
        ttr: null,
        errorText: null,
      }))
      setPlanSeq(planSeq + created.length)
      setBatchId(res.batch_id)
      setPlans(created)
      setGap(null)
      setReview(null)
      setBrief(null)
      setHtmlBrief(null)
      const detail = await apiClient.headlessGetBatch(res.batch_id)
      setBatch(detail)
      setPlans(created.map((plan) => applyBatchToPlan(plan, detail)))
      setNotice('批跑已提交，进度会实时回填。')
    } catch (err) {
      reportError(err)
    } finally {
      setBusy((prev) => ({ ...prev, batch: false }))
    }
  }

  async function handleRefreshJobs() {
    setBusy((prev) => ({ ...prev, jobs: true }))
    setError(null)
    try {
      const res = await apiClient.headlessListJobs({ status: 'SUCCEEDED' })
      setExistingJobs(res.jobs)
    } catch (err) {
      reportError(err)
    } finally {
      setBusy((prev) => ({ ...prev, jobs: false }))
    }
  }

  async function handleAddExistingJob(jobId: string) {
    if (plans.some((plan) => plan.noJobId === jobId)) {
      setNotice('这套方案已经在对比列表里了。')
      return
    }
    setBusy((prev) => ({ ...prev, jobs: true }))
    setError(null)
    try {
      const res = await apiClient.headlessGetJobResult(jobId)
      const metrics = noMetricsFromResult(res.result ?? null)
      const nextIndex = planSeq + 1
      setPlanSeq(nextIndex)
      setPlans((prev) => [
        ...prev,
        {
          key: `plan-${jobId}`,
          planId: `plan-${nextIndex}`,
          label: `方案 ${nextIndex}`,
          noJobId: jobId,
          noStatus: res.job.status,
          desJobId: null,
          desStatus: null,
          solveStatus: metrics.solveStatus,
          objectiveTotal: metrics.objectiveTotal,
          serviceLevel: metrics.serviceLevel,
          otif: null,
          ttr: null,
          errorText: res.job.error_message ?? null,
        },
      ])
      setGap(null)
      setReview(null)
      setBrief(null)
      setHtmlBrief(null)
    } catch (err) {
      reportError(err)
    } finally {
      setBusy((prev) => ({ ...prev, jobs: false }))
    }
  }

  async function handleStartStress(planKey: string) {
    const plan = plans.find((item) => item.key === planKey)
    if (!plan) return
    const replications = Number(stressReplications)
    if (!Number.isFinite(replications) || replications < 1) {
      setError('压测复制次数必须是不小于 1 的数字。')
      return
    }
    setBusy((prev) => ({ ...prev, stress: true }))
    setError(null)
    try {
      const res = await apiClient.headlessSubmitDesFromNo({
        no_job_id: plan.noJobId,
        replications: Math.floor(replications),
        seed: 42,
        des_config: { enable_disruptions: stressWithDisruptions, record_traces: false },
      })
      setPlans((prev) =>
        prev.map((item) =>
          item.key === planKey ? { ...item, desJobId: res.job_id, desStatus: res.status } : item,
        ),
      )
      setNotice('压测任务已提交，完成后会自动回填准时交付率与恢复时间风险带。')
    } catch (err) {
      reportError(err)
    } finally {
      setBusy((prev) => ({ ...prev, stress: false }))
    }
  }

  async function handleEvaluateGap() {
    const scope = requireScope()
    if (!scope) return
    if (plans.length === 0) {
      setError('请先准备至少一套方案（批跑或加入既有已解方案）。')
      return
    }
    setBusy((prev) => ({ ...prev, gap: true }))
    setError(null)
    setNotice(null)
    try {
      const specs = planSpecs(plans)
      const res =
        mode === 'official'
          ? await apiClient.headlessEvaluateGapFromJobsStateful(assumptionSetId.trim(), {
              project_id: scope.project_id,
              scenario_id: scope.scenario_id,
              plans: specs,
              baseline_plan_id: baselinePlanId || undefined,
            })
          : await apiClient.headlessEvaluateGapFromJobs({
              ...ledgerFrames(scope),
              project_id: scope.project_id,
              scenario_id: scope.scenario_id,
              plans: specs,
              baseline_plan_id: baselinePlanId || undefined,
            })
      setGap(res)
      setReview(null)
      setBrief(null)
      setHtmlBrief(null)
      setNotice('AOP 缺口评估完成。')
    } catch (err) {
      reportError(err)
    } finally {
      setBusy((prev) => ({ ...prev, gap: false }))
    }
  }

  async function handleRunReview() {
    const scope = requireScope()
    if (!scope) return
    if (!gap) {
      setError('请先完成第 ③ 区的 AOP 缺口评估，再生成质询。')
      return
    }
    setBusy((prev) => ({ ...prev, review: true }))
    setError(null)
    try {
      const res =
        mode === 'official'
          ? await apiClient.headlessExecutiveReviewStateful(assumptionSetId.trim(), {
              project_id: scope.project_id,
              scenario_id: scope.scenario_id,
              plans: planSpecs(plans),
              baseline_plan_id: baselinePlanId || undefined,
            })
          : await apiClient.headlessExecutiveReview({
              gap_report: gap,
              plans: gap.plans ?? [],
            })
      setReview(res)
      setNotice('分权式 AI 质询已生成。')
    } catch (err) {
      reportError(err)
    } finally {
      setBusy((prev) => ({ ...prev, review: false }))
    }
  }

  async function handleExport(fmt: 'html' | 'xlsx') {
    const scope = requireScope()
    if (!scope) return
    if (!gap) {
      setError('请先完成第 ③ 区的 AOP 缺口评估，再导出决策简报。')
      return
    }
    setBusy((prev) => ({ ...prev, brief: true }))
    setError(null)
    try {
      const res =
        mode === 'official'
          ? await apiClient.headlessExecutiveBriefStateful(assumptionSetId.trim(), {
              project_id: scope.project_id,
              scenario_id: scope.scenario_id,
              plans: planSpecs(plans),
              baseline_plan_id: baselinePlanId || undefined,
              fmt,
            })
          : await apiClient.headlessExecutiveBrief({
              gap_report: gap,
              plans: gap.plans ?? [],
              fmt,
              title: '高管决策简报（沙盘草稿）',
            })
      setBrief(res)
      if (fmt === 'html') setHtmlBrief(res)
      setNotice(fmt === 'html' ? '网页版简报已生成，可直接下载。' : '核对包已生成，可下载表格文件。')
    } catch (err) {
      reportError(err)
    } finally {
      setBusy((prev) => ({ ...prev, brief: false }))
    }
  }

  function handleDownloadHtml() {
    const htmlSource = htmlBrief?.html ?? brief?.html
    if (!htmlSource) return
    const blob = new Blob([htmlSource], { type: 'text/html;charset=utf-8' })
    const url = URL.createObjectURL(blob)
    const anchor = document.createElement('a')
    anchor.href = url
    anchor.download = mode === 'sandbox' ? '高管决策简报（沙盘草稿）.html' : '高管决策简报.html'
    document.body.appendChild(anchor)
    anchor.click()
    anchor.remove()
    URL.revokeObjectURL(url)
  }

  const briefArtifact = brief?.artifacts[0] ?? null
  const briefDownloadUrl = briefArtifact
    ? apiClient.headlessBriefDownloadUrl(briefArtifact.path.split(/[\\/]/).pop() ?? '')
    : null

  return (
    <div className="space-y-4">
      {/* 顶部：模式切换 + 工程/情景 + 流程引导 */}
      <section className="surface-card p-4">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div>
            <h2 className="text-sm font-semibold text-[var(--text-primary)]">
              决策总览与方案对比（高管闭环）
            </h2>
            <p className="mt-0.5 text-xs text-[var(--text-muted)]">
              改假设 → 确认版本 → 批跑/对比方案 → 一键压测 → 对比 AOP 缺口 → 查看 AI 质询 → 导出决策简报
            </p>
          </div>
          <div className="inline-flex rounded-md border border-[var(--border-subtle)] p-0.5 text-xs">
            <button
              type="button"
              onClick={() => setMode('official')}
              className={`rounded px-2.5 py-1 font-medium ${
                mode === 'official'
                  ? 'bg-[var(--accent-primary)] text-white'
                  : 'text-[var(--text-secondary)]'
              }`}
            >
              正式模式
            </button>
            <button
              type="button"
              onClick={() => setMode('sandbox')}
              className={`rounded px-2.5 py-1 font-medium ${
                mode === 'sandbox'
                  ? 'bg-[var(--accent-primary)] text-white'
                  : 'text-[var(--text-secondary)]'
              }`}
            >
              沙盘模式
            </button>
          </div>
        </div>

        <div className="mt-3 grid gap-3 md:grid-cols-2">
          <div className="text-xs text-[var(--text-secondary)]">
            工程：<span className="font-medium text-[var(--text-primary)]">{projectId ?? '未选择'}</span>
          </div>
          <label className="text-xs text-[var(--text-secondary)]">
            情景
            <select
              className="ml-2 rounded-[var(--radius-sm)] border border-[var(--border-subtle)] px-2 py-1 text-xs"
              value={scenarioId}
              onChange={(event) => setScenarioId(event.target.value)}
            >
              {scenarios.length === 0 ? <option value="">暂无情景</option> : null}
              {scenarios.map((scenario) => (
                <option key={scenario.scenario_id} value={scenario.scenario_id}>
                  {scenario.scenario_name ?? scenario.scenario_id}
                </option>
              ))}
            </select>
          </label>
        </div>

        <div className="mt-2 text-xs text-[var(--text-secondary)]">
          {mode === 'official'
            ? '正式模式：台账必须先保存并确认版本；批跑、缺口、质询与简报都走正式口径，结论可用于对外发布（仍受两套门禁约束）。'
            : '沙盘模式：台账不写库、不确认；批跑不带台账底座，缺口、质询与简报一律标注草稿态，不能用于对外发布。'}
        </div>

        {error ? (
          <div className="mt-3 rounded-[var(--radius-sm)] bg-[var(--danger-soft)] p-3 text-xs text-[var(--danger)]">
            {error}
          </div>
        ) : null}
        {errorDetail ? (
          <div className="mt-1 text-xs text-[var(--text-secondary)]">
            <TechDetails>
              <div className="whitespace-pre-wrap break-words">{errorDetail}</div>
            </TechDetails>
          </div>
        ) : null}
        {notice ? (
          <div className="mt-2 rounded-[var(--radius-sm)] bg-[var(--bg-surface-muted)] p-3 text-xs text-[var(--text-secondary)]">
            {notice}
          </div>
        ) : null}
      </section>

      <AssumptionLedgerPanel
        mode={mode}
        assumptionSetId={assumptionSetId}
        onAssumptionSetIdChange={setAssumptionSetId}
        draft={draft}
        onDraftChange={onDraftChange}
        siteOptions={siteOptions}
        gate={gate}
        report={report}
        versionHash={versionHash}
        dirty={dirty}
        busy={busy}
        onValidate={handleValidate}
        onSave={handleSave}
        onLoad={handleLoad}
        onConfirm={handleConfirm}
      />

      <PlanRunPanel
        mode={mode}
        presets={presets}
        selectedPresetIds={selectedPresetIds}
        onTogglePreset={(presetId) =>
          setSelectedPresetIds((prev) =>
            prev.includes(presetId) ? prev.filter((id) => id !== presetId) : [...prev, presetId],
          )
        }
        presetParams={presetParams}
        onPresetParamChange={(name, value) =>
          setPresetParams((prev) => ({ ...prev, [name]: value }))
        }
        periodDays={periodDays}
        onPeriodDaysChange={setPeriodDays}
        numPeriods={numPeriods}
        onNumPeriodsChange={setNumPeriods}
        startDate={startDate}
        onStartDateChange={setStartDate}
        plans={plans}
        batch={batch}
        existingJobs={existingJobs}
        busy={busy}
        stressReplications={stressReplications}
        onStressReplicationsChange={setStressReplications}
        stressWithDisruptions={stressWithDisruptions}
        onStressWithDisruptionsChange={setStressWithDisruptions}
        onLaunchBatch={handleLaunchBatch}
        onRefreshJobs={handleRefreshJobs}
        onAddExistingJob={handleAddExistingJob}
        onRemovePlan={(key) => {
          setPlans((prev) => prev.filter((plan) => plan.key !== key))
          setGap(null)
          setReview(null)
          setBrief(null)
          setHtmlBrief(null)
        }}
        onPlanLabelChange={(key, label) =>
          setPlans((prev) => prev.map((plan) => (plan.key === key ? { ...plan, label } : plan)))
        }
        onStartStress={handleStartStress}
      />

      <GapTradeoffPanel
        mode={mode}
        gap={gap}
        plans={plans}
        baselinePlanId={baselinePlanId}
        onBaselineChange={setBaselinePlanId}
        onEvaluate={handleEvaluateGap}
        busy={busy.gap}
      />

      <DualGatePanel mode={mode} gap={gap} assumptionGate={gate} />

      <GovernanceBriefPanel
        mode={mode}
        review={review}
        brief={brief}
        busy={{ review: busy.review, brief: busy.brief }}
        onRunReview={handleRunReview}
        onExport={handleExport}
        onDownloadHtml={handleDownloadHtml}
        htmlAvailable={Boolean(htmlBrief?.html)}
        briefDownloadUrl={briefDownloadUrl}
        briefDownloadName={briefArtifact ? briefArtifact.path.split(/[\\/]/).pop() ?? null : null}
      />

      <TechDetails>
        <div>当前模式：{mode === 'official' ? '正式' : '沙盘'}</div>
        <div>假设集编码：{assumptionSetId}</div>
        {batchId ? <div>批处理编号：{batchId}</div> : null}
        {versionHash ? <div>台账版本哈希：{versionHash}</div> : null}
      </TechDetails>
    </div>
  )
}
