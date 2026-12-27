import type { GapReportResponse, GapTradeoffCard } from '../../api/types'
import {
  GAP_STATUS_TEXT,
  JUDGE_STATE_TEXT,
  businessText,
  formatDays,
  formatMoney,
  formatNumber,
  formatRatio,
  planIdText,
} from './executiveLabels'
import type { ExecutiveMode, PlanDraft } from './executiveState'
import { TechDetails } from './TechDetails'

function segmentAmount(unit: string, amount: number): string {
  if (unit === 'CNY') return formatMoney(amount)
  if (unit === 'RATIO') return formatRatio(amount)
  return formatNumber(amount)
}

/** 可加段合计：无任何可加段（无毛利口径）时显示「缺少毛利口径，无法计算」，绝不显示 ¥0。 */
function waterfallTotalText(value: number | null | undefined): string {
  if (value === null || value === undefined || !Number.isFinite(value)) {
    return '缺少毛利口径，无法计算'
  }
  return formatMoney(value)
}

/** 口径判定进度：1/4 项已判定，3 项待补口径。 */
function judgeProgressText(card: GapTradeoffCard): string | null {
  const total = card.total_target_count
  const judged = card.judged_target_count
  if (typeof total !== 'number' || typeof judged !== 'number' || total <= 0) return null
  const pending = Math.max(total - judged, 0)
  return `${judged}/${total} 项已判定，${pending} 项待补口径`
}

export interface GapTradeoffPanelProps {
  mode: ExecutiveMode
  gap: GapReportResponse | null
  plans: PlanDraft[]
  baselinePlanId: string
  onBaselineChange: (planId: string) => void
  onEvaluate: () => void
  busy: boolean
}

function CardView({ card, plan }: { card: GapTradeoffCard; plan: PlanDraft | undefined }) {
  const additive = card.waterfall.filter((segment) => segment.additive)
  const nonAdditive = card.waterfall.filter((segment) => !segment.additive)
  const judgeProgress = judgeProgressText(card)
  return (
    <div className="rounded-[var(--radius-sm)] border border-[var(--border-subtle)] p-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="text-sm font-medium text-[var(--text-primary)]">{card.label || card.plan_id}</div>
        <div className="flex flex-wrap items-center gap-2">
          {judgeProgress ? (
            <span className="rounded-full bg-[var(--bg-surface-muted)] px-2 py-0.5 text-[11px] text-[var(--text-secondary)]">
              口径判定进度：{judgeProgress}
            </span>
          ) : null}
          <span className="rounded-full bg-[var(--bg-surface-muted)] px-2 py-0.5 text-[11px] text-[var(--text-secondary)]">
            经营状态：{GAP_STATUS_TEXT[card.business_status] ?? card.business_status}
          </span>
        </div>
      </div>

      {/* 关键口径：毛利 / 库存资金占用额与营运资金成本分列 / OTIF P10 / TTR P90 */}
      <div className="mt-2 grid gap-2 text-xs md:grid-cols-4">
        <div className="rounded-[var(--radius-sm)] bg-[var(--bg-surface-muted)] p-2">
          <div className="text-[var(--text-muted)]">毛利缺口</div>
          <div className="mt-0.5 font-medium text-[var(--text-primary)]">
            {formatMoney(card.gross_profit_shortfall_cny)}
          </div>
        </div>
        <div className="rounded-[var(--radius-sm)] bg-[var(--bg-surface-muted)] p-2">
          <div className="text-[var(--text-muted)]">库存资金占用额</div>
          <div className="mt-0.5 font-medium text-[var(--text-primary)]">
            {formatMoney(card.working_capital_cny)}
          </div>
          <div className="mt-0.5 text-[11px] text-[var(--text-muted)]">
            营运资金成本：{formatMoney(card.working_capital_cost_cny)}
          </div>
        </div>
        <div className="rounded-[var(--radius-sm)] bg-[var(--bg-surface-muted)] p-2">
          <div className="text-[var(--text-muted)]">准时交付率下界（P10）</div>
          <div className="mt-0.5 font-medium text-[var(--text-primary)]">
            {formatRatio(card.otif_p10)}
          </div>
        </div>
        <div className="rounded-[var(--radius-sm)] bg-[var(--bg-surface-muted)] p-2">
          <div className="text-[var(--text-muted)]">恢复时间 P90</div>
          <div className="mt-0.5 font-medium text-[var(--text-primary)]">
            {plan?.ttr ? formatDays(plan.ttr.p90) : '未压测'}
          </div>
        </div>
      </div>

      {/* 逐指标缺口 */}
      <table className="mt-3 w-full text-left text-xs">
        <thead className="text-[var(--text-muted)]">
          <tr>
            <th className="py-1 pr-2">指标</th>
            <th className="py-1 pr-2">目标</th>
            <th className="py-1 pr-2">实际</th>
            <th className="py-1 pr-2">未达标幅度</th>
            <th className="py-1 pr-2">判定</th>
            <th className="py-1">口径判定</th>
          </tr>
        </thead>
        <tbody>
          {card.metrics.map((metric) => (
            <tr key={metric.metric} className="border-t border-[var(--border-subtle)]">
              <td className="py-1 pr-2">{metric.label}</td>
              <td className="py-1 pr-2">
                {metric.metric === 'otif_ratio'
                  ? formatRatio(metric.target)
                  : formatMoney(metric.target)}
              </td>
              <td className="py-1 pr-2">
                {metric.metric === 'otif_ratio'
                  ? formatRatio(metric.actual)
                  : formatMoney(metric.actual)}
              </td>
              <td className="py-1 pr-2">
                {metric.shortfall === null
                  ? '—'
                  : metric.metric === 'otif_ratio'
                    ? formatRatio(metric.shortfall)
                    : formatMoney(metric.shortfall)}
              </td>
              <td className="py-1 pr-2">
                {GAP_STATUS_TEXT[metric.status] ?? metric.status}
                {metric.note ? (
                  <span className="ml-1 text-[11px] text-[var(--text-muted)]">
                    （{planIdText(businessText(metric.note))}）
                  </span>
                ) : null}
              </td>
              <td className="py-1">
                {metric.judge_state
                  ? (JUDGE_STATE_TEXT[metric.judge_state] ?? metric.judge_state)
                  : '—'}
              </td>
            </tr>
          ))}
        </tbody>
      </table>

      {/* 缺口瀑布：可加项与非可加项分列 */}
      <div className="mt-3 grid gap-3 md:grid-cols-2">
        <div>
          <div className="text-xs font-medium text-[var(--text-primary)]">
            毛利缺口瀑布（可加项，合计 = 毛利缺口）
          </div>
          <ul className="mt-1.5 space-y-1 text-xs text-[var(--text-secondary)]">
            {additive.length === 0 ? (
              <li className="text-[var(--text-muted)]">未设毛利目标或缺少毛利实际值，不做分解。</li>
            ) : (
              additive.map((segment) => (
                <li key={segment.key} className="flex items-start justify-between gap-2">
                  <span>{segment.label}</span>
                  <span className="font-medium text-[var(--text-primary)]">
                    {segmentAmount(segment.unit, segment.amount)}
                  </span>
                </li>
              ))
            )}
          </ul>
          <div className="mt-1.5 border-t border-[var(--border-subtle)] pt-1.5 text-xs">
            可加项合计：
            <span
              className={
                card.waterfall_total_cny === null || card.waterfall_total_cny === undefined
                  ? 'font-medium text-[var(--text-muted)]'
                  : 'font-medium'
              }
            >
              {waterfallTotalText(card.waterfall_total_cny)}
            </span>
          </div>
        </div>
        <div>
          <div className="text-xs font-medium text-[var(--text-primary)]">
            非可加项（不计入金额合计，单独看）
          </div>
          <ul className="mt-1.5 space-y-1 text-xs text-[var(--text-secondary)]">
            {nonAdditive.length === 0 ? (
              <li className="text-[var(--text-muted)]">本次没有需要单独列示的非可加项。</li>
            ) : (
              nonAdditive.map((segment) => (
                <li key={segment.key}>
                  <div className="flex items-start justify-between gap-2">
                    <span>{segment.label}</span>
                    <span className="font-medium text-[var(--text-primary)]">
                      {segmentAmount(segment.unit, segment.amount)}
                    </span>
                  </div>
                </li>
              ))
            )}
          </ul>
        </div>
      </div>

      {/* 确定性行动建议 */}
      <div className="mt-3">
        <div className="text-xs font-medium text-[var(--text-primary)]">行动建议（按确定性规则生成）</div>
        <ul className="mt-1 list-disc space-y-1 pl-4 text-xs text-[var(--text-secondary)]">
          {card.actions.map((action) => (
            <li key={action}>{planIdText(businessText(action))}</li>
          ))}
        </ul>
      </div>

      {/* 后端给出的口径 / 来源说明（含任务编号与原始口径名）默认收进技术细节 */}
      <TechDetails>
        <div>方案标识：{card.plan_id}</div>
        <div>成本结构：{JSON.stringify(card.cost_structure)}</div>
        <div>行动建议原文：{card.actions.join('；')}</div>
        {card.metrics
          .filter((metric) => Boolean(metric.note))
          .map((metric) => (
            <div key={`${metric.metric}-note-raw`}>
              {metric.label} 判定说明原文：{metric.note}
            </div>
          ))}
        {card.notes.map((note) => (
          <div key={note}>口径说明：{note}</div>
        ))}
        {card.waterfall
          .filter((segment) => Boolean(segment.note))
          .map((segment) => (
            <div key={`${segment.key}-note`}>
              {segment.label}：{segment.note}
            </div>
          ))}
      </TechDetails>
    </div>
  )
}

export function GapTradeoffPanel({
  mode,
  gap,
  plans,
  baselinePlanId,
  onBaselineChange,
  onEvaluate,
  busy,
}: GapTradeoffPanelProps) {
  return (
    <section className="surface-card p-4">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h3 className="text-sm font-semibold text-[var(--text-primary)]">
            ③ AOP 缺口瀑布与方案权衡卡
          </h3>
          <p className="mt-0.5 text-xs text-[var(--text-muted)]">
            毛利缺口按可加项分解；库存资金占用与准时交付率下界是非可加项，单独列示、不并入金额合计。
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <label className="text-xs text-[var(--text-secondary)]">
            对比基准
            <select
              className="ml-2 rounded-[var(--radius-sm)] border border-[var(--border-subtle)] px-2 py-1 text-xs"
              value={baselinePlanId}
              onChange={(event) => onBaselineChange(event.target.value)}
            >
              <option value="">不设基准</option>
              {plans.map((plan) => (
                <option key={plan.key} value={plan.planId}>
                  {plan.label}
                </option>
              ))}
            </select>
          </label>
          <button
            type="button"
            onClick={onEvaluate}
            disabled={busy || plans.length === 0}
            className="rounded-[var(--radius-sm)] bg-[var(--accent-primary)] px-3 py-1.5 text-xs text-white hover:bg-[var(--accent-primary-hover)] disabled:opacity-50"
          >
            {busy ? '评估中…' : '对比 AOP 缺口'}
          </button>
        </div>
      </div>

      {mode === 'sandbox' ? (
        <div className="mt-2 rounded-[var(--radius-sm)] bg-[var(--warning-soft)] px-3 py-2 text-xs text-[var(--warning)]">
          沙盘草稿：用当前表单里的台账与 AOP 目标做无状态评估，结果不可用于对外发布。
        </div>
      ) : null}

      {gap?.warnings && gap.warnings.length > 0 ? (
        <div className="mt-3 rounded-[var(--radius-sm)] bg-[var(--warning-soft)] p-3 text-xs">
          <div className="font-medium text-[var(--warning)]">口径提醒（来自后端）</div>
          <ul className="mt-1 list-disc space-y-1 pl-4 text-[var(--text-secondary)]">
            {gap.warnings.map((warning) => (
              <li key={warning}>{businessText(warning)}</li>
            ))}
          </ul>
        </div>
      ) : null}

      {!gap ? (
        <div className="mt-3 text-xs text-[var(--text-muted)]">
          还没有缺口结论：先在上一区准备好方案，再点「对比 AOP 缺口」。
        </div>
      ) : (
        <div className="mt-3 space-y-3">
          {gap.cards.map((card) => (
            <CardView
              key={card.plan_id}
              card={card}
              plan={plans.find((plan) => plan.planId === card.plan_id)}
            />
          ))}
          <TechDetails>
            <div>基准方案：{gap.baseline_plan_id ?? '未设'}</div>
            <div>目标口径：{JSON.stringify(gap.target)}</div>
            <div>容差：达标 {gap.on_track_tolerance} / 有风险 {gap.at_risk_tolerance}</div>
            {gap.version_hash ? <div>台账版本哈希：{gap.version_hash}</div> : null}
            {(gap.warnings ?? []).map((warning) => (
              <div key={`warn-raw-${warning}`}>口径提醒原文：{warning}</div>
            ))}
            {gap.notes.map((note) => (
              <div key={note}>口径说明：{note}</div>
            ))}
          </TechDetails>
        </div>
      )}
    </section>
  )
}
