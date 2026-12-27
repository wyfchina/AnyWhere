import type { AssumptionGateDecision, GapReportResponse } from '../../api/types'
import { businessText, gateBadge, planIdText } from './executiveLabels'
import type { ExecutiveMode } from './executiveState'
import { TechDetails } from './TechDetails'

export interface DualGatePanelProps {
  mode: ExecutiveMode
  gap: GapReportResponse | null
  assumptionGate: AssumptionGateDecision | null
}

function Badge({ flag }: { flag: boolean | null }) {
  const badge = gateBadge(flag)
  const color =
    badge.tone === 'positive'
      ? 'var(--positive)'
      : badge.tone === 'danger'
        ? 'var(--danger)'
        : 'var(--warning)'
  const background =
    badge.tone === 'positive'
      ? 'var(--positive-soft)'
      : badge.tone === 'danger'
        ? 'var(--danger-soft)'
        : 'var(--warning-soft)'
  return (
    <span
      className="inline-block rounded-full px-2.5 py-1 text-xs font-medium"
      style={{ background, color }}
    >
      {badge.text}
    </span>
  )
}

export function DualGatePanel({ mode, gap, assumptionGate }: DualGatePanelProps) {
  const draft = gap ? gap.assumption_set_confirmed === false : mode === 'sandbox'
  return (
    <section className="surface-card p-4">
      <h3 className="text-sm font-semibold text-[var(--text-primary)]">④ 双门禁（分开判定，不互相顶替）</h3>
      <p className="mt-0.5 text-xs text-[var(--text-muted)]">
        「模型计算可发布性」管方案数值能否对外发布；「AOP 缺口口径可发布性」管缺口结论口径是否齐备。
        任一未通过都如实标注，系统不会把不可发布的结果显示成可发布。
      </p>

      {draft ? (
        <div className="mt-3 rounded-[var(--radius-sm)] bg-[var(--warning-soft)] px-3 py-2 text-xs text-[var(--warning)]">
          草稿态：本次结论来自沙盘或未确认的假设集版本，不可用于对外发布。
        </div>
      ) : null}

      {assumptionGate ? (
        <div className="mt-3 rounded-[var(--radius-sm)] bg-[var(--bg-surface-muted)] p-3 text-xs">
          <div className="flex flex-wrap items-center gap-2">
            <span className="font-medium text-[var(--text-primary)]">假设集确认门禁</span>
            <Badge flag={assumptionGate.passed ? true : false} />
            <span className="text-[var(--text-secondary)]">{businessText(assumptionGate.message)}</span>
          </div>
          <div className="mt-1.5 text-[var(--text-secondary)]">
            什么时候触发：假设集保存后未确认，或确认后又被改动。系统会做什么：拦住所有正式流程。
            现场怎么处理：回到第 ① 区重新确认假设集版本。
          </div>
        </div>
      ) : null}

      {!gap ? (
        <div className="mt-3 text-xs text-[var(--text-muted)]">
          完成第 ③ 区的缺口评估后，这里会逐方案列出两套门禁的判定与原因。
        </div>
      ) : (
        <div className="mt-3 space-y-3">
          {gap.cards.map((card) => (
            <div
              key={`gate-${card.plan_id}`}
              className="rounded-[var(--radius-sm)] border border-[var(--border-subtle)] p-3"
            >
              <div className="text-xs font-medium text-[var(--text-primary)]">
                {card.label || card.plan_id}
              </div>
              <div className="mt-2 grid gap-3 md:grid-cols-2">
                <div>
                  <div className="flex items-center gap-2">
                    <span className="text-xs text-[var(--text-secondary)]">模型计算可发布性</span>
                    <Badge flag={card.kpi_publishable} />
                  </div>
                  <div className="mt-1 text-xs text-[var(--text-secondary)]">
                    {planIdText(businessText(card.kpi_gate_reason)) || '后端未给出原因说明'}
                  </div>
                </div>
                <div>
                  <div className="flex items-center gap-2">
                    <span className="text-xs text-[var(--text-secondary)]">AOP 缺口口径可发布性</span>
                    <Badge flag={card.gap_publishable} />
                  </div>
                  <div className="mt-1 text-xs text-[var(--text-secondary)]">
                    {planIdText(businessText(card.gap_gate_reason)) || '后端未给出原因说明'}
                  </div>
                </div>
              </div>
              <TechDetails>
                <div>方案标识：{card.plan_id}</div>
                <div>模型计算可发布性原始值：{String(card.kpi_publishable)}</div>
                <div>缺口口径可发布性原始值：{String(card.gap_publishable)}</div>
                <div>模型计算可发布性原因原文：{card.kpi_gate_reason}</div>
                <div>缺口口径可发布性原因原文：{card.gap_gate_reason}</div>
              </TechDetails>
            </div>
          ))}
        </div>
      )}
    </section>
  )
}
