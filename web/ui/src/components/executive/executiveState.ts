/**
 * Phase 4 / 4.4：高管决策闭环的**表单草稿**类型与「草稿 → 后端台账载荷」转换。
 *
 * 边界：这里只把界面输入整理成后端契约要求的五表载荷；**不做任何校验**——
 * 合法性判定一律交给后端统一 registry 校验（前端不写第二套规则）。
 */
import type {
  AopMetric,
  AopTargetRow,
  AssumptionFrames,
  AssumptionRow,
  AssumptionRunParamRow,
  AssumptionSiteStateRow,
} from '../../api/types'

export type ExecutiveMode = 'official' | 'sandbox'

export interface LedgerAssumptionDraft {
  key: string
  assumption_type: string
  scope: string
  target_id: string
  multiplier: string
  note: string
}

export interface LedgerSiteStateDraft {
  key: string
  site_id: string
  inclusion_type: string
  /** '' = 不覆盖库内既有开闭状态；'true' / 'false' = 显式指定。 */
  initially_open: '' | 'true' | 'false'
  note: string
}

export interface LedgerDraft {
  name: string
  description: string
  assumptions: LedgerAssumptionDraft[]
  siteStates: LedgerSiteStateDraft[]
  /** 库存资金成本年化率（空串 = 不覆盖）。 */
  wacc: string
  /** 经营目标模式（空串 = 不覆盖）。 */
  objectiveMode: string
  /** AOP 四项指标（空串 = 不设目标、不判定）。 */
  aop: Record<AopMetric, string>
}

export interface PlanDraft {
  key: string
  planId: string
  label: string
  noJobId: string
  noStatus: string
  desJobId: string | null
  desStatus: string | null
  solveStatus: string | null
  objectiveTotal: number | null
  serviceLevel: number | null
  otif: { mean: number | null; p10: number | null; p50: number | null; p90: number | null } | null
  ttr: { p50: number | null; p90: number | null; max: number | null; triggerRate: number | null } | null
  errorText: string | null
}

export const AOP_METRICS: AopMetric[] = [
  'revenue_cny',
  'gross_profit_cny',
  'working_capital_cny',
  'otif_ratio',
]

let draftKeySeed = 0

export function nextDraftKey(prefix: string): string {
  draftKeySeed += 1
  return `${prefix}-${draftKeySeed}`
}

export function emptyLedgerDraft(): LedgerDraft {
  return {
    name: '高管决策假设集',
    description: '',
    assumptions: [
      {
        key: nextDraftKey('assumption'),
        assumption_type: 'DEMAND_CHANGE',
        scope: 'GLOBAL',
        target_id: '*',
        multiplier: '1.00',
        note: '',
      },
    ],
    siteStates: [],
    wacc: '',
    objectiveMode: '',
    aop: {
      revenue_cny: '',
      gross_profit_cny: '',
      working_capital_cny: '',
      otif_ratio: '',
    },
  }
}

function parseOptionalNumber(raw: string): number | null {
  const text = raw.trim()
  if (text === '') return null
  const value = Number(text)
  return Number.isFinite(value) ? value : null
}

/** 草稿 → 后端五表载荷（不做校验；非法值原样交给后端统一校验报错）。 */
export function buildAssumptionFrames(
  draft: LedgerDraft,
  scope: { project_id: string; scenario_id: string; assumption_set_id: string },
): AssumptionFrames {
  const assumptions: AssumptionRow[] = draft.assumptions
    .filter((row) => row.assumption_type.trim() !== '')
    .map((row) => {
      const multiplier = parseOptionalNumber(row.multiplier)
      return {
        assumption_set_id: scope.assumption_set_id,
        assumption_type: row.assumption_type as AssumptionRow['assumption_type'],
        scope: row.scope as AssumptionRow['scope'],
        target_id: row.target_id.trim() === '' ? '*' : row.target_id.trim(),
        multiplier: multiplier === null ? (row.multiplier.trim() === '' ? 1 : Number.NaN) : multiplier,
        note: row.note.trim() === '' ? null : row.note.trim(),
      }
    })

  const siteStates: AssumptionSiteStateRow[] = draft.siteStates
    .filter((row) => row.site_id.trim() !== '')
    .map((row) => ({
      assumption_set_id: scope.assumption_set_id,
      site_id: row.site_id.trim(),
      inclusion_type: row.inclusion_type as AssumptionSiteStateRow['inclusion_type'],
      initially_open:
        row.initially_open === '' ? null : row.initially_open === 'true',
      note: row.note.trim() === '' ? null : row.note.trim(),
    }))

  const wacc = parseOptionalNumber(draft.wacc)
  const runParams: AssumptionRunParamRow[] =
    wacc === null && draft.objectiveMode.trim() === ''
      ? []
      : [
          {
            assumption_set_id: scope.assumption_set_id,
            wacc_annual_rate: wacc,
            objective_mode:
              draft.objectiveMode.trim() === ''
                ? null
                : (draft.objectiveMode as AssumptionRunParamRow['objective_mode']),
          },
        ]

  const aopTargets: AopTargetRow[] = AOP_METRICS.filter(
    (metric) => draft.aop[metric].trim() !== '',
  ).map((metric) => ({
    assumption_set_id: scope.assumption_set_id,
    metric,
    target_value: Number(draft.aop[metric]) as number,
  }))

  return {
    assumption_set: [
      {
        project_id: scope.project_id,
        scenario_id: scope.scenario_id,
        assumption_set_id: scope.assumption_set_id,
        name: draft.name.trim() === '' ? '高管决策假设集' : draft.name.trim(),
        description: draft.description.trim() === '' ? null : draft.description.trim(),
      },
    ],
    assumptions,
    aop_targets: aopTargets,
    site_states: siteStates,
    run_params: runParams,
  }
}

/** 已保存五表 → 表单草稿（读取已保存版本时回填）。 */
export function framesToDraft(frames: AssumptionFrames): LedgerDraft {
  const header = frames.assumption_set[0]
  const runParam = frames.run_params[0]
  const draft = emptyLedgerDraft()
  draft.name = header?.name ?? draft.name
  draft.description = header?.description ?? ''
  draft.assumptions = frames.assumptions.map((row) => ({
    key: nextDraftKey('assumption'),
    assumption_type: row.assumption_type,
    scope: row.scope,
    target_id: row.target_id,
    multiplier: String(row.multiplier ?? ''),
    note: row.note ?? '',
  }))
  draft.siteStates = frames.site_states.map((row) => ({
    key: nextDraftKey('site'),
    site_id: row.site_id,
    inclusion_type: row.inclusion_type,
    initially_open:
      row.initially_open === null || row.initially_open === undefined
        ? ''
        : row.initially_open
          ? 'true'
          : 'false',
    note: row.note ?? '',
  }))
  draft.wacc =
    runParam?.wacc_annual_rate === null || runParam?.wacc_annual_rate === undefined
      ? ''
      : String(runParam.wacc_annual_rate)
  draft.objectiveMode = runParam?.objective_mode ?? ''
  const aop: Record<AopMetric, string> = {
    revenue_cny: '',
    gross_profit_cny: '',
    working_capital_cny: '',
    otif_ratio: '',
  }
  for (const row of frames.aop_targets) {
    aop[row.metric] = String(row.target_value)
  }
  draft.aop = aop
  return draft
}

/** 方案草稿 → 后端 job 闭环方案规格（未压测的方案不传 des_job_id）。 */
export function planSpecs(plans: PlanDraft[]): Array<Record<string, unknown>> {
  return plans.map((plan) => {
    const spec: Record<string, unknown> = {
      plan_id: plan.planId,
      label: plan.label,
      no_job_id: plan.noJobId,
    }
    if (plan.desJobId) spec.des_job_id = plan.desJobId
    return spec
  })
}
