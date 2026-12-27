/**
 * Phase 4 / 4.4：高管决策闭环的**展示层**中文文案与数值格式化。
 *
 * 严格边界：这里只做「后端枚举值 → 通俗中文」「数值 → 业务可读单位」的呈现映射，
 * **不含任何判定逻辑**——校验、缺口、门禁、质询结论一律取后端返回值。
 */

/** 假设类型（后端 registry 枚举 → 中文）。 */
export const ASSUMPTION_TYPE_LABEL: Record<string, string> = {
  RAW_MATERIAL_PRICE: '原材料价格',
  DEMAND_CHANGE: '需求增减',
  TARIFF_RATE: '关税税率',
}

/** 假设作用域。 */
export const ASSUMPTION_SCOPE_LABEL: Record<string, string> = {
  GLOBAL: '全局（整套方案）',
  BY_RAW_SKU: '按原材料物料',
  BY_PERIOD: '按计划期',
}

/** 假设类型允许的作用域（用于表单下拉收敛；后端仍会二次校验）。 */
export const ASSUMPTION_TYPE_SCOPES: Record<string, string[]> = {
  RAW_MATERIAL_PRICE: ['GLOBAL', 'BY_RAW_SKU'],
  DEMAND_CHANGE: ['GLOBAL', 'BY_PERIOD'],
  TARIFF_RATE: ['GLOBAL'],
}

/** 候选站点取舍三态。 */
export const INCLUSION_TYPE_LABEL: Record<string, string> = {
  INCLUDE: '强制开启',
  CONSIDER: '交由模型决定开闭',
  EXCLUDE: '强制关闭',
}

/** 经营目标模式。 */
export const OBJECTIVE_MODE_LABEL: Record<string, string> = {
  MIN_COST: '总成本最小化',
  MAX_PROFIT: '总利润最大化',
}

/** AOP 四项指标：中文名 + 单位 + 填写提示（口径说明来自后端 registry 描述）。 */
export const AOP_METRIC_META: Record<string, { label: string; unit: string; hint: string }> = {
  revenue_cny: { label: '收入', unit: '元', hint: '下限目标：实际收入不低于该值' },
  gross_profit_cny: { label: '毛利', unit: '元', hint: '下限目标：实际毛利不低于该值' },
  working_capital_cny: {
    label: '库存资金占用',
    unit: '元',
    hint: '上限目标：期末库存资金占用不高于该值',
  },
  otif_ratio: {
    label: '准时交付率（OTIF）',
    unit: '比率',
    hint: '下限目标：取交付风险下界（P10），填写 0–1 之间的比率',
  },
}

/** 缺口判定状态。 */
export const GAP_STATUS_TEXT: Record<string, string> = {
  ON_TRACK: '达标',
  AT_RISK: '有风险',
  GAP_EXCEEDED: '未达标',
  UNKNOWN: '无法判定',
  INCOMPLETE: '口径不全，待补证',
}

/** 指标判定态（严格区分「未设目标」与「已设目标但缺实际值 / 口径残缺」）。 */
export const JUDGE_STATE_TEXT: Record<string, string> = {
  NOT_TARGETED: '未设目标',
  JUDGED: '已判定',
  DATA_MISSING: '已设目标但缺实际值，待补口径',
  CALIBER_GAP: '已设目标但口径残缺，待补证',
}

/** 任务状态。 */
export const JOB_STATUS_TEXT: Record<string, string> = {
  QUEUED: '排队中',
  RUNNING: '运行中',
  SUCCEEDED: '已完成',
  FAILED: '失败',
  CANCELLED: '已取消',
  TIMED_OUT: '超时',
}

/** 质询严重级别。 */
export const SEVERITY_TEXT: Record<string, string> = {
  CRITICAL: '严重',
  HIGH: '高',
  MEDIUM: '中',
  LOW: '低',
}

/** 规则合规核查结论。 */
export const COMPLIANCE_STATUS_TEXT: Record<string, string> = {
  PASS: '通过',
  WARN: '提醒',
  CHALLENGE: '必答质询',
}

/** 四角色中文名（隔离审计与分组标题用）。 */
export const ROLE_LABEL: Record<string, string> = {
  knowledge_expander: '知识拓展',
  anomaly_diagnoser: '异常诊断',
  compliance_auditor: '规则合规',
  premise_falsifier: '对抗式前提证伪',
}

/** 台账五表的中文名（校验报告定位用）。 */
export const TABLE_LABEL: Record<string, string> = {
  business_assumption_sets: '商业假设集',
  business_assumptions: '商业假设明细',
  aop_targets: 'AOP 目标',
  business_assumption_site_states: '商业假设·候选站点取舍',
  business_assumption_run_params: '商业假设·运行口径参数',
}

/** 台账五表字段的中文名（校验报告定位用）。 */
export const FIELD_LABEL: Record<string, Record<string, string>> = {
  business_assumption_sets: {
    project_id: '工程编码',
    scenario_id: '情景编码',
    assumption_set_id: '假设集编码',
    name: '假设集名称',
    description: '口径说明',
    version: '版本号',
    status: '状态',
  },
  business_assumptions: {
    assumption_set_id: '假设集编码',
    assumption_type: '假设类型',
    scope: '作用域',
    target_id: '作用目标',
    multiplier: '乘子',
    note: '备注',
    source: '依据来源',
  },
  aop_targets: {
    assumption_set_id: '假设集编码',
    metric: '指标',
    target_value: '目标值',
    period: '目标期间',
    note: '备注',
  },
  business_assumption_site_states: {
    assumption_set_id: '假设集编码',
    site_id: '站点编码',
    inclusion_type: '选址纳入类型',
    initially_open: '初始是否开启',
    note: '备注',
    source: '依据来源',
  },
  business_assumption_run_params: {
    assumption_set_id: '假设集编码',
    wacc_annual_rate: '库存资金成本年化率',
    objective_mode: '经营目标模式',
    note: '备注',
    source: '依据来源',
  },
}

/** 校验问题定位文案：表 → 行 → 字段，全部中文（原始标识收进技术细节）。 */
export function issueLocationText(issue: {
  table: string
  row_id: string | null
  field: string | null
  row_index: number | null
}): string {
  const table = TABLE_LABEL[issue.table] ?? '台账数据'
  const parts = [table]
  if (issue.row_id) {
    parts.push(`第 ${issue.row_id} 行`)
  } else if (issue.row_index !== null && issue.row_index !== undefined) {
    parts.push(`第 ${issue.row_index + 1} 行`)
  }
  if (issue.field) {
    parts.push(FIELD_LABEL[issue.table]?.[issue.field] ?? '该字段')
  }
  return parts.join(' · ')
}

/** 假设集确认门禁：三段式中文（什么时候触发 → 系统会做什么 → 现场怎么处理）。 */
export function assumptionGateGuidance(reasonCode: string): {
  when: string
  action: string
  handling: string
} {
  switch (reasonCode) {
    case 'UNSAVED':
      return {
        when: '台账内容还没有写入工程库（尚未保存，也没有读取已保存版本）。',
        action: '系统不会放行任何正式流程；「校验（不写库）」只做沙盘检查，不产生正式版本。',
        handling: '先核对内容，点「保存到工程库」，再点「确认假设集版本」。',
      }
    case 'NOT_CONFIRMED':
      return {
        when: '假设集保存后尚未确认版本，或换了假设集编码。',
        action: '系统会拦住所有正式批跑、正式缺口评估、正式质询与正式简报，只放行沙盘草稿。',
        handling: '请在「商业假设台账」区核对内容后点「确认假设集版本」，再重新发起正式流程。',
      }
    case 'DATA_CHANGED':
      return {
        when: '确认之后又改动了台账内容，当前内容与已确认版本不一致。',
        action: '系统会拦住正式流程，避免用未重新确认的口径出具结论。',
        handling: '请重新点「确认假设集版本」锁定最新内容，再发起正式流程。',
      }
    case 'VALIDATION_ERROR':
      return {
        when: '台账里有填错或互相矛盾的单元格。',
        action: '系统会拒绝保存与确认，并逐条标出出错的表、行、字段。',
        handling: '请按下方「校验问题」逐条修正后重试。',
      }
    default:
      return {
        when: '假设集当前版本已确认。',
        action: '系统允许发起正式批跑、正式缺口评估、正式质询与正式简报。',
        handling: '若再改动台账，需要重新确认版本。',
      }
  }
}

/** 金额格式化：元 → 「¥1,234.5 万」/「¥1.2 亿」。 */
export function formatMoney(value: number | null | undefined): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return '无口径'
  const abs = Math.abs(value)
  const sign = value < 0 ? '-' : ''
  if (abs >= 1e8) return `${sign}¥${(abs / 1e8).toFixed(2)} 亿`
  if (abs >= 1e4) return `${sign}¥${(abs / 1e4).toFixed(1)} 万`
  return `${sign}¥${abs.toFixed(0)}`
}

/** 比率格式化：0.9234 → 92.34%。 */
export function formatRatio(value: number | null | undefined, digits = 2): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return '无口径'
  return `${(value * 100).toFixed(digits)}%`
}

/** 天数格式化。 */
export function formatDays(value: number | null | undefined): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return '无口径'
  return `${value.toFixed(1)} 天`
}

/** 通用数值格式化（乘子等）；只在存在小数位时去掉尾随 0。 */
export function formatNumber(value: number | null | undefined, digits = 3): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return '无口径'
  const text = value.toFixed(digits)
  return text.includes('.') ? text.replace(/\.?0+$/, '') : text
}

/** 三态门禁徽标（true 可发布 / false 不可发布 / 其他 未判定），绝不美化。 */
export function gateBadge(flag: boolean | null | undefined): {
  state: 'PUBLISHABLE' | 'BLOCKED' | 'UNDECIDED'
  text: string
  tone: 'positive' | 'danger' | 'warning'
} {
  if (flag === true) return { state: 'PUBLISHABLE', text: '可发布', tone: 'positive' }
  if (flag === false) return { state: 'BLOCKED', text: '不可发布', tone: 'danger' }
  return { state: 'UNDECIDED', text: '未判定', tone: 'warning' }
}

/** 时间戳 → 本地可读时间（工程细节用）。 */
export function formatDateTime(value: string | null | undefined): string {
  if (!value) return '—'
  const parsed = new Date(value)
  if (Number.isNaN(parsed.getTime())) return value
  return parsed.toLocaleString('zh-CN', { hour12: false })
}

/**
 * 后端文案里的内部方案标识（plan-1…）→ 前台中文方案名。
 * 只做呈现映射：文案本身、判定与数值都不改动。
 */
export function planIdText(text: string | null | undefined): string {
  if (!text) return ''
  return text.replace(/\bplan-(\d+)\b/g, '方案 $1')
}

/** 三向经营权衡预设的必填参数（后端字段名 → 前台中文名）。 */
const PRESET_PARAM_LABEL: Record<string, string> = {
  wacc_annual_rate: '库存资金成本年化率',
  min_service_level: '服务水平下限',
}

/**
 * 技术标识 → 现场中文业务词。
 *
 * 边界：只做**呈现映射**，不改动任何判定；业务编码（成品 / 原料 / 站点等现场编码）一律原样保留，
 * 便于现场定位到具体物料 / 站点。原始后端报错全文由调用方收进「查看技术细节」折叠块。
 */
const TECH_TERM_LABEL: Array<[RegExp, string]> = [
  [/inventory\s*\+\s*unit_values/gi, '库存明细 + 物料单价口径'],
  [/inventory_policies\.stockout_penalty_cny_per_unit/g, '库存策略表中的单位缺货惩罚金额'],
  [/default_unmet_penalty_cny_per_unit/g, '默认未满足需求惩罚金额'],
  [/stockout_penalty_cny_per_unit/g, '单位缺货惩罚金额'],
  [/default_unmet_penalty/g, '默认未满足需求惩罚'],
  [/unmet_penalty/g, '未满足需求惩罚'],
  [/inventory_policies/g, '库存策略表'],
  [/solve_status/g, '求解状态'],
  [/status=SUCCEEDED/g, '状态=已完成'],
  [/status=FAILED/g, '状态=失败'],
  [/status=TIMED_OUT/g, '状态=超时'],
  [/status=RUNNING/g, '状态=运行中'],
  [/status=QUEUED/g, '状态=排队中'],
  [/status=CANCELLED/g, '状态=已取消'],
  [/\bINFEASIBLE\b/g, '不可行'],
  [/\bOPTIMAL\b/g, '最优'],
  [/\bFEASIBLE\b/g, '可行'],
  [/wacc_annual_rate/g, '库存资金成本年化率'],
  [/working_capital_cost_cny/g, '营运资金成本金额'],
  [/working_capital_cny/g, '库存资金占用金额'],
  [/working_capital/g, '库存资金占用'],
  [/unit_values/g, '物料单价表'],
  [/unit_value_cny/g, '物料单价金额'],
  [/unit_value/g, '物料单价'],
  [/ending_qty/g, '期末数量'],
  [/beginning_qty/g, '期初数量'],
  [/period_days/g, '每期天数'],
  [/gross_profit_cny/g, '毛利金额'],
  [/profit_cny/g, '毛利金额'],
  [/revenue_cny/g, '收入金额'],
  [/otif_ratio/g, '准时交付率'],
  [/sku_id/g, '物料编码'],
  [/site_id/g, '站点编码'],
  [/cost_breakdown/g, '成本分项'],
  [/path_detail/g, '全路径明细'],
  [/caliber_gaps/g, '口径缺口'],
]

/** Python / 后端异常类名 → 中文业务说法（只替换呈现，不隐藏错误）。 */
const EXCEPTION_LABEL: Array<[RegExp, string]> = [
  [/\bValueError\b\s*[：:]?\s*/g, '数据校验未通过：'],
  [/\bTypeError\b\s*[：:]?\s*/g, '数据类型不符：'],
  [/\bKeyError\b\s*[：:]?\s*/g, '缺少必要字段：'],
  [/\bRuntimeError\b\s*[：:]?\s*/g, '运行被系统拦下：'],
  [/\bZeroDivisionError\b\s*[：:]?\s*/g, '除数为零：'],
]

/** 复制一份带全局标志的正则（避免 `test()` 与 `replace()` 共用 `lastIndex` 状态）。 */
function globalOf(pattern: RegExp): RegExp {
  return new RegExp(pattern.source, pattern.flags.includes('g') ? pattern.flags : `${pattern.flags}g`)
}

/** 复制一份不带全局标志的正则（仅用于探测，不替换）。 */
function plainOf(pattern: RegExp): RegExp {
  return new RegExp(pattern.source, pattern.flags.replace('g', ''))
}

/** 是否命中了技术字样（用于决定是否需要把原始全文收进技术细节）。 */
export function hasTechnicalTerms(text: string | null | undefined): boolean {
  if (!text) return false
  return [...EXCEPTION_LABEL, ...TECH_TERM_LABEL].some(([pattern]) => plainOf(pattern).test(text))
}

/**
 * 业务句子里的技术标识 → 中文业务词（**不追加任何后缀**）。
 *
 * 用于门禁原因、口径说明、行动建议、口径提醒等「后端已给出中文、但夹带技术标识」的文案：
 * 只替换呈现，判定、状态码与业务编码（成品 / 原料 / 站点等现场编码）一律不动。
 */
export function businessText(text: string | null | undefined): string {
  if (!text) return text ?? ''
  let mapped = text
  for (const [pattern, label] of [...EXCEPTION_LABEL, ...TECH_TERM_LABEL]) {
    const global = globalOf(pattern)
    if (global.test(mapped)) mapped = mapped.replace(global, label)
  }
  return mapped
}

/**
 * 后端报错文案 → 前台中文业务提示。
 * 只做文案映射：命中不了就原样透出，判定与状态码一律不动。
 */
export function friendlyErrorText(text: string): string {
  if (!text) return text
  const preset = text.match(/经营权衡预设需要显式参数\s*'([a-z_]+)'/)
  if (preset) {
    const name = PRESET_PARAM_LABEL[preset[1]] ?? '预设必填数值'
    return `经营权衡预设还缺必填数值「${name}」，请在第 ② 区补齐后再发起批跑；系统不会替你臆造数值。`
  }
  const mapped = businessText(text)
  if (mapped === text) return text
  const collapsed = mapped.replace(/\s{2,}/g, ' ').trim()
  return `${collapsed}（原始报错全文见「查看技术细节」）`
}
