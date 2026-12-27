import type { ReactNode } from 'react'
import type { ExecutiveBriefResponse, ExecutiveReviewResponse } from '../../api/types'
import {
  COMPLIANCE_STATUS_TEXT,
  ROLE_LABEL,
  SEVERITY_TEXT,
  businessText,
  planIdText,
} from './executiveLabels'
import type { ExecutiveMode } from './executiveState'
import { TechDetails } from './TechDetails'

/**
 * 主界面业务句子呈现：先把夹带的技术标识映射为中文业务词，再映射内部方案标识。
 * 只做呈现映射；判定、数值与状态一律取后端返回值，原始技术全文仍留在「查看技术细节」。
 */
function biz(text: string | null | undefined): string {
  return planIdText(businessText(text))
}

export interface GovernanceBriefPanelProps {
  mode: ExecutiveMode
  review: ExecutiveReviewResponse | null
  brief: ExecutiveBriefResponse | null
  busy: { review: boolean; brief: boolean }
  onRunReview: () => void
  onExport: (fmt: 'html' | 'xlsx') => void
  onDownloadHtml: () => void
  /** 最近一次网页版简报是否已生成（导出核对包后网页版入口仍保留）。 */
  htmlAvailable: boolean
  briefDownloadUrl: string | null
  briefDownloadName: string | null
}

function SectionTitle({ children }: { children: ReactNode }) {
  return (
    <div className="mt-3 text-xs font-semibold text-[var(--text-primary)]">{children}</div>
  )
}

export function GovernanceBriefPanel({
  mode,
  review,
  brief,
  busy,
  onRunReview,
  onExport,
  onDownloadHtml,
  htmlAvailable,
  briefDownloadUrl,
  briefDownloadName,
}: GovernanceBriefPanelProps) {
  return (
    <section className="surface-card p-4">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h3 className="text-sm font-semibold text-[var(--text-primary)]">
            ⑤ 分权式 AI 质询与决策简报导出
          </h3>
          <p className="mt-0.5 text-xs text-[var(--text-muted)]">
            四个角色各自只看自己该看的证据切片，互相隔离；AI 只有强制质询权，没有商业否决权。
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <button
            type="button"
            onClick={onRunReview}
            disabled={busy.review}
            className="rounded-[var(--radius-sm)] border border-[var(--border-subtle)] px-3 py-1.5 text-xs text-[var(--text-secondary)] hover:bg-[var(--bg-surface-hover)] disabled:opacity-50"
          >
            {busy.review ? '生成中…' : '生成分权式 AI 质询'}
          </button>
          <button
            type="button"
            onClick={() => onExport('html')}
            disabled={busy.brief}
            className="rounded-[var(--radius-sm)] bg-[var(--accent-primary)] px-3 py-1.5 text-xs text-white hover:bg-[var(--accent-primary-hover)] disabled:opacity-50"
          >
            {busy.brief ? '导出中…' : '导出高管决策简报（网页版）'}
          </button>
          <button
            type="button"
            onClick={() => onExport('xlsx')}
            disabled={busy.brief}
            className="rounded-[var(--radius-sm)] border border-[var(--border-subtle)] px-3 py-1.5 text-xs text-[var(--text-secondary)] hover:bg-[var(--bg-surface-hover)] disabled:opacity-50"
          >
            导出核对包（表格）
          </button>
        </div>
      </div>

      {mode === 'sandbox' ? (
        <div className="mt-2 rounded-[var(--radius-sm)] bg-[var(--warning-soft)] px-3 py-2 text-xs text-[var(--warning)]">
          沙盘草稿：质询与简报都会显式标注草稿态，不能当作正式决策依据对外发布。
        </div>
      ) : null}

      {/* 治理红线声明（后端原文） */}
      {review ? (
        <div className="mt-3 space-y-1.5 rounded-[var(--radius-sm)] bg-[var(--bg-surface-muted)] p-3 text-xs text-[var(--text-secondary)]">
          <div className="font-medium text-[var(--text-primary)]">AI 的权限边界（后端固定声明）</div>
          <div>· {review.non_veto_statement}</div>
          <div>· {review.no_mutation_statement}</div>
          {review.draft ? (
            <div className="text-[var(--warning)]">· 本次质询为草稿态（假设集版本未确认）。</div>
          ) : null}
        </div>
      ) : null}

      {!review ? (
        <div className="mt-3 text-xs text-[var(--text-muted)]">
          还没有质询结论：完成第 ③ 区缺口评估后，点「生成分权式 AI 质询」。
        </div>
      ) : (
        <div className="mt-2">
          {/* 必答质询项 */}
          <SectionTitle>必答质询项（{review.mandatory_challenges.length} 项）</SectionTitle>
          {review.mandatory_challenges.length === 0 ? (
            <div className="mt-1 text-xs text-[var(--text-muted)]">本次没有必答质询项。</div>
          ) : (
            <ul className="mt-1.5 space-y-2">
              {review.mandatory_challenges.map((item) => (
                <li
                  key={item.challenge_id}
                  className="rounded-[var(--radius-sm)] border border-[var(--danger-soft)] bg-[var(--danger-soft)] p-2.5 text-xs"
                >
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="rounded-full bg-[var(--bg-surface)] px-2 py-0.5 text-[11px] text-[var(--text-secondary)]">
                      {ROLE_LABEL[item.source_role] ?? '质询角色'}
                    </span>
                    <span className="text-[11px] text-[var(--danger)]">
                      {SEVERITY_TEXT[item.severity] ?? item.severity}
                    </span>
                    <span className="font-medium text-[var(--text-primary)]">{item.title}</span>
                  </div>
                  <div className="mt-1 text-[var(--text-secondary)]">{biz(item.summary)}</div>
                  <div className="mt-1 text-[var(--text-primary)]">
                    需要回答：{biz(item.question)}
                  </div>
                  <div className="mt-1 text-[var(--text-secondary)]">
                    建议动作：{biz(item.suggested_action)}
                  </div>
                </li>
              ))}
            </ul>
          )}

          {/* 规则合规 */}
          <SectionTitle>规则合规核查（{review.compliance_checks.length} 项）</SectionTitle>
          <ul className="mt-1.5 space-y-2">
            {review.compliance_checks.map((item) => (
              <li
                key={item.rule_id}
                className="rounded-[var(--radius-sm)] border border-[var(--border-subtle)] p-2.5 text-xs"
              >
                <div className="flex flex-wrap items-center gap-2">
                  <span className="font-medium text-[var(--text-primary)]">{item.rule_name}</span>
                  <span className="rounded-full bg-[var(--bg-surface-muted)] px-2 py-0.5 text-[11px] text-[var(--text-secondary)]">
                    {COMPLIANCE_STATUS_TEXT[item.status] ?? item.status}
                  </span>
                  {item.mandatory_challenge ? (
                    <span className="text-[11px] text-[var(--danger)]">必答</span>
                  ) : null}
                </div>
                <div className="mt-1 grid gap-1 text-[var(--text-secondary)] md:grid-cols-3">
                  <div>什么时候触发：{biz(item.when_triggered)}</div>
                  <div>系统会做什么：{biz(item.system_action)}</div>
                  <div>现场怎么处理：{biz(item.field_guidance)}</div>
                </div>
                <div className="mt-1 text-[var(--text-secondary)]">
                  实际值：{biz(item.observed_value_text)}；阈值：
                  {biz(item.threshold_text)}
                </div>
                {item.technical_detail ? (
                  <TechDetails>
                    <div>{item.technical_detail}</div>
                  </TechDetails>
                ) : null}
              </li>
            ))}
          </ul>

          {/* 对抗式前提证伪 */}
          <SectionTitle>对抗式前提证伪（{review.premise_challenges.length} 项）</SectionTitle>
          <ul className="mt-1.5 space-y-2">
            {review.premise_challenges.map((item) => (
              <li
                key={item.challenge_id}
                className="rounded-[var(--radius-sm)] border border-[var(--border-subtle)] p-2.5 text-xs"
              >
                <div className="flex flex-wrap items-center gap-2">
                  <span className="font-medium text-[var(--text-primary)]">{item.title}</span>
                  <span className="text-[11px] text-[var(--warning)]">
                    {SEVERITY_TEXT[item.severity] ?? item.severity}
                  </span>
                </div>
                <div className="mt-1 text-[var(--text-secondary)]">
                  隐含前提：{biz(item.implicit_assumption)}
                </div>
                <div className="mt-1 text-[var(--text-secondary)]">
                  反证依据：{biz(item.falsification_evidence)}
                </div>
                <div className="mt-1 text-[var(--text-secondary)]">
                  失效后果：{biz(item.failure_consequence)}
                </div>
                <div className="mt-1 text-[var(--text-secondary)]">
                  建议验证：{biz(item.suggested_experiment)}
                </div>
                <div className="mt-1 text-[var(--text-primary)]">
                  需要决策人回答：{biz(item.question_for_owner)}
                </div>
                {item.technical_detail ? (
                  <TechDetails>
                    <div>{item.technical_detail}</div>
                  </TechDetails>
                ) : null}
              </li>
            ))}
          </ul>

          {/* 异常诊断 */}
          <SectionTitle>异常诊断（{review.anomalies.length} 项）</SectionTitle>
          <ul className="mt-1.5 space-y-2">
            {review.anomalies.map((item) => (
              <li
                key={item.anomaly_id}
                className="rounded-[var(--radius-sm)] border border-[var(--border-subtle)] p-2.5 text-xs"
              >
                <div className="flex flex-wrap items-center gap-2">
                  <span className="font-medium text-[var(--text-primary)]">{item.title}</span>
                  <span className="text-[11px] text-[var(--warning)]">
                    {SEVERITY_TEXT[item.severity] ?? item.severity}
                  </span>
                </div>
                <div className="mt-1 text-[var(--text-secondary)]">
                  {biz(item.impact_summary)}
                </div>
                {item.verified_facts.length > 0 ? (
                  <div className="mt-1 text-[var(--text-secondary)]">
                    已核验事实：{biz(item.verified_facts.join('；'))}
                  </div>
                ) : null}
                {item.hypotheses_to_verify.length > 0 ? (
                  <div className="mt-1 text-[var(--text-secondary)]">
                    待核查假设：{biz(item.hypotheses_to_verify.join('；'))}
                  </div>
                ) : null}
                <div className="mt-1 text-[var(--text-secondary)]">
                  建议动作：{biz(item.recommended_action)}
                </div>
                {item.uncertainty_note ? (
                  <div className="mt-1 text-[11px] text-[var(--text-muted)]">
                    {biz(item.uncertainty_note)}
                  </div>
                ) : null}
                <TechDetails>
                  <div>{item.technical_detail || '无补充技术说明'}</div>
                  {(item.evidence_refs ?? []).map((ref) => (
                    <div key={ref.evidence_id}>
                      {ref.source_field} = {JSON.stringify(ref.observed_value)}（{ref.interpretation}）
                    </div>
                  ))}
                </TechDetails>
              </li>
            ))}
          </ul>

          {/* 知识拓展 */}
          <SectionTitle>知识拓展洞察（{review.knowledge_insights.length} 项）</SectionTitle>
          <ul className="mt-1.5 space-y-2">
            {review.knowledge_insights.map((item) => (
              <li
                key={item.insight_id}
                className="rounded-[var(--radius-sm)] border border-[var(--border-subtle)] p-2.5 text-xs"
              >
                <div className="font-medium text-[var(--text-primary)]">{item.title}</div>
                <div className="mt-1 text-[var(--text-secondary)]">
                  {biz(item.mechanism_explanation)}
                </div>
                {item.candidate_levers.length > 0 ? (
                  <div className="mt-1 text-[var(--text-secondary)]">
                    可选抓手：{biz(item.candidate_levers.join('；'))}
                  </div>
                ) : null}
                <div className="mt-1 text-[11px] text-[var(--text-muted)]">
                  适用证据：{biz(item.applicable_evidence)}
                </div>
              </li>
            ))}
          </ul>

          {/* 门控摘要 + 隔离审计（技术细节） */}
          <div className="mt-3 rounded-[var(--radius-sm)] bg-[var(--bg-surface-muted)] p-3 text-xs">
            <div className="text-[var(--text-secondary)]">
              质询门控状态：{biz(review.gate_summary.gate_label)}；必答{' '}
              {review.gate_summary.mandatory_count} 项、提醒 {review.gate_summary.warn_count} 项、异常{' '}
              {review.gate_summary.anomaly_count} 项。
            </div>
            {review.gate_summary.blocking_reason ? (
              <div className="mt-1 text-[var(--text-secondary)]">
                说明：{biz(review.gate_summary.blocking_reason)}
              </div>
            ) : null}
            <TechDetails>
              <div>质询编号：{review.review_id}</div>
              <div>证据切片哈希：{review.evidence_sha256}</div>
              <div>规则引擎版本：{review.governance_engine_version}</div>
              {review.isolation_audits.map((audit) => (
                <div key={audit.role_id}>
                  {ROLE_LABEL[audit.role_id] ?? audit.role_id}：可见字段 {audit.allowed_fields.length}{' '}
                  个、屏蔽字段 {audit.blocked_fields.length} 个，切片 {audit.slice_bytes} 字节
                </div>
              ))}
            </TechDetails>
          </div>
        </div>
      )}

      {/* 导出结果 */}
      {brief ? (
        <div className="mt-3 rounded-[var(--radius-sm)] border border-[var(--border-subtle)] p-3 text-xs">
          <div className="flex flex-wrap items-center gap-2">
            <span className="font-medium text-[var(--text-primary)]">简报已生成</span>
            {brief.draft ? (
              <span className="rounded-full bg-[var(--warning-soft)] px-2 py-0.5 text-[11px] text-[var(--warning)]">
                草稿态
              </span>
            ) : (
              <span className="rounded-full bg-[var(--positive-soft)] px-2 py-0.5 text-[11px] text-[var(--positive)]">
                正式版本
              </span>
            )}
          </div>
          <div className="mt-2 flex flex-wrap items-center gap-2">
            {htmlAvailable || brief.html ? (
              <button
                type="button"
                onClick={onDownloadHtml}
                className="rounded-[var(--radius-sm)] border border-[var(--border-subtle)] px-2.5 py-1 text-[11px] text-[var(--text-secondary)] hover:bg-[var(--bg-surface-hover)]"
              >
                下载网页版简报
              </button>
            ) : null}
            {briefDownloadUrl ? (
              <a
                href={briefDownloadUrl}
                download={briefDownloadName ?? undefined}
                className="rounded-[var(--radius-sm)] border border-[var(--border-subtle)] px-2.5 py-1 text-[11px] text-[var(--text-secondary)] hover:bg-[var(--bg-surface-hover)]"
              >
                {brief.fmt === 'xlsx' ? '下载核对包（表格）' : '下载已导出文件'}
              </a>
            ) : null}
          </div>
          <TechDetails>
            <div>简报编号：{String(brief.brief.brief_id ?? '')}</div>
            <div>导出格式：{brief.fmt}</div>
            {brief.artifacts.map((artifact) => (
              <div key={artifact.path}>
                {artifact.format} · {artifact.bytes} 字节 · {artifact.path}
              </div>
            ))}
          </TechDetails>
        </div>
      ) : null}
    </section>
  )
}
