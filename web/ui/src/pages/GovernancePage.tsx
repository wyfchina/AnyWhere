import { useMutation, useQuery } from '@tanstack/react-query'
import {
  AlertTriangle,
  BookOpen,
  CheckCircle2,
  ChevronDown,
  ChevronUp,
  Eye,
  FileCheck2,
  Flame,
  Scale,
  SearchCheck,
  ShieldAlert,
  ShieldCheck,
} from 'lucide-react'
import { useEffect, useState } from 'react'
import { apiClient } from '../api/client'
import type {
  GovernanceChallengeResponseItem,
  GovernanceReviewPacket,
  GovernanceSignOffDecision,
  ProjectItem,
  RunSnapshotSummary,
} from '../api/types'
import { useWorkspaceStore } from '../store/workspaceStore'

interface GovernancePageProps {
  project: ProjectItem | undefined
  runs: RunSnapshotSummary[]
  onRefreshAll: () => void
}

const SEVERITY_LABELS: Record<string, { text: string; cls: string }> = {
  CRITICAL: { text: '严重', cls: 'bg-red-500/15 text-red-600 dark:text-red-400' },
  HIGH: { text: '高风险', cls: 'bg-amber-500/15 text-amber-600 dark:text-amber-400' },
  MEDIUM: { text: '中风险', cls: 'bg-blue-500/15 text-blue-600 dark:text-blue-400' },
  LOW: { text: '平稳', cls: 'bg-emerald-500/15 text-emerald-600 dark:text-emerald-400' },
}

const COMPLIANCE_BADGE: Record<string, { text: string; cls: string }> = {
  PASS: { text: '通过', cls: 'bg-emerald-500/15 text-emerald-600 dark:text-emerald-400' },
  WARN: { text: '预警提示', cls: 'bg-amber-500/15 text-amber-600 dark:text-amber-400' },
  CHALLENGE: { text: '触发必答质询', cls: 'bg-red-500/15 text-red-600 dark:text-red-400' },
}

export function GovernancePage({ project, runs, onRefreshAll }: GovernancePageProps) {
  const { benchmarkRunId, setActiveNav, pushToast } = useWorkspaceStore()

  const [targetRunId, setTargetRunId] = useState<string>('')
  const [benchRunId, setBenchRunId] = useState<string>('')
  const [minOtifPct, setMinOtifPct] = useState<number>(92)
  const [maxSingleSourcePct, setMaxSingleSourcePct] = useState<number>(35)
  const [viewMode, setViewMode] = useState<'business' | 'engineering'>('business')
  const [roleTab, setRoleTab] = useState<'anomaly' | 'compliance' | 'falsifier' | 'knowledge'>('anomaly')
  const [activePacket, setActivePacket] = useState<GovernanceReviewPacket | null>(null)
  const [historyOpen, setHistoryOpen] = useState<boolean>(false)

  // 人工门控签批表单状态
  const [responsesMap, setResponsesMap] = useState<
    Record<string, { stance: GovernanceChallengeResponseItem['stance']; text: string }>
  >({})
  const [decision, setDecision] = useState<GovernanceSignOffDecision>('APPROVE_WITH_RISK')
  const [deciderName, setDeciderName] = useState<string>('')
  const [deciderRole, setDeciderRole] = useState<string>('供应链运营负责人')
  const [rationale, setRationale] = useState<string>('')
  const [riskStatement, setRiskStatement] = useState<string>('')

  useEffect(() => {
    if (runs.length > 0 && (!targetRunId || !runs.some((r) => r.run_id === targetRunId))) {
      setTargetRunId(runs[0].run_id)
    }
    if (benchmarkRunId && runs.some((r) => r.run_id === benchmarkRunId)) {
      setBenchRunId(benchmarkRunId)
    }
  }, [runs, targetRunId, benchmarkRunId])

  const targetRun = runs.find((r) => r.run_id === targetRunId)

  const historyQuery = useQuery({
    queryKey: ['governance-reviews', project?.project_id, targetRunId],
    queryFn: () => apiClient.listGovernanceReviews(project?.project_id, targetRunId || undefined),
    enabled: Boolean(project?.project_id),
  })

  const syncPacketForm = (pkt: GovernanceReviewPacket) => {
    setActivePacket(pkt)
    const nextMap: Record<string, { stance: GovernanceChallengeResponseItem['stance']; text: string }> = {}
    for (const ch of pkt.mandatory_challenges) {
      nextMap[ch.challenge_id] = { stance: 'ACCEPT_RISK', text: '' }
    }
    setResponsesMap(nextMap)
  }

  const reviewMut = useMutation({
    mutationFn: () =>
      apiClient.runGovernanceReview({
        project_id: project!.project_id,
        scenario_id: targetRun!.scenario_id,
        run_id: targetRun!.run_id,
        benchmark_run_id: benchRunId && benchRunId !== targetRun!.run_id ? benchRunId : null,
        thresholds: {
          min_otif: minOtifPct / 100,
          max_single_source_cost_share: maxSingleSourcePct / 100,
        },
      }),
    onSuccess: (pkt) => {
      syncPacketForm(pkt)
      void historyQuery.refetch()
      pushToast(
        pkt.gate_summary.mandatory_count > 0 ? 'info' : 'success',
        pkt.gate_summary.mandatory_count > 0
          ? `审查完成：提出 ${pkt.gate_summary.mandatory_count} 项必答质询，等待决策人签批`
          : '审查完成：未触及红线，满足直接放行条件',
      )
    },
    onError: (err) => {
      pushToast('error', err instanceof Error ? err.message : '发起四分权审查失败')
    },
  })

  const loadReviewMut = useMutation({
    mutationFn: (rid: string) => apiClient.getGovernanceReview(rid),
    onSuccess: (pkt) => {
      syncPacketForm(pkt)
      pushToast('info', '已载入历史审查记录')
    },
  })

  const signoffMut = useMutation({
    mutationFn: () => {
      const resList: GovernanceChallengeResponseItem[] = (activePacket?.mandatory_challenges ?? []).map((ch) => {
        const cur = responsesMap[ch.challenge_id] ?? { stance: 'ACCEPT_RISK', text: '' }
        return {
          challenge_id: ch.challenge_id,
          stance: cur.stance,
          response_text: cur.text.trim(),
        }
      })
      return apiClient.submitGovernanceSignOff(activePacket!.review_id, {
        decision,
        decider_name: deciderName.trim(),
        decider_role: deciderRole.trim(),
        rationale: rationale.trim(),
        accepted_risk_statement: riskStatement.trim(),
        responses: resList.filter((r) => r.response_text.length > 0),
      })
    },
    onSuccess: (res) => {
      setActivePacket(res.review)
      void historyQuery.refetch()
      onRefreshAll()
      pushToast('success', `签批已入库：${res.signoff.decision_label}`)
    },
    onError: (err) => {
      pushToast('error', err instanceof Error ? err.message : '签批提交失败，请核对质询回应与责任声明')
    },
  })

  const gate = activePacket?.gate_summary
  const isReleased = gate?.gate_status === 'CLEAR' || gate?.gate_status === 'RELEASED_WITH_SIGN_OFF'
  const isReturned = gate?.gate_status === 'RETURNED_FOR_REVISION'

  return (
    <div className="space-y-5 pb-8">
      {/* 顶部控制台 */}
      <section className="surface-card flex flex-wrap items-center justify-between gap-3 p-4">
        <div className="flex items-center gap-3">
          <div className="flex h-9 w-9 items-center justify-center rounded-lg bg-[var(--accent-primary-soft)] text-[var(--accent-primary)]">
            <ShieldAlert className="h-5 w-5" />
          </div>
          <div>
            <h2 className="text-sm font-semibold">分权式 AI 异常诊断、规则合规与前提证伪</h2>
            <p className="text-[11px] text-[var(--text-muted)]">
              数据隔离的四角色独立审查 · 仅授予强制质询权 · 不行使商业硬否决权 · 权责一致签批留痕
            </p>
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-2 text-xs">
          <select
            value={targetRunId}
            onChange={(e) => setTargetRunId(e.target.value)}
            aria-label="待审查运行方案"
            className="h-8 rounded-md border border-[var(--border-subtle)] bg-[var(--bg-canvas)] px-2.5"
          >
            {runs.map((r) => (
              <option key={r.run_id} value={r.run_id}>
                待审方案：{r.scenario_id}（{r.backend}）
              </option>
            ))}
          </select>

          <select
            value={benchRunId}
            onChange={(e) => setBenchRunId(e.target.value)}
            aria-label="对比基准方案"
            className="h-8 rounded-md border border-[var(--border-subtle)] bg-[var(--bg-canvas)] px-2.5"
          >
            <option value="">无基准对照（单方案独立审查）</option>
            {runs
              .filter((r) => r.run_id !== targetRunId)
              .map((r) => (
                <option key={r.run_id} value={r.run_id}>
                  对比基准：{r.scenario_id}（{r.backend}）
                </option>
              ))}
          </select>

          <label className="inline-flex items-center gap-1 rounded-md border border-[var(--border-subtle)] bg-[var(--bg-canvas)] px-2 py-1">
            <span className="text-[11px] text-[var(--text-muted)]">履约底线 %</span>
            <input
              type="number"
              min={50}
              max={100}
              value={minOtifPct}
              onChange={(e) => setMinOtifPct(Math.min(100, Math.max(50, Number(e.target.value) || 92)))}
              className="w-12 bg-transparent text-right outline-none"
            />
          </label>

          <label className="inline-flex items-center gap-1 rounded-md border border-[var(--border-subtle)] bg-[var(--bg-canvas)] px-2 py-1">
            <span className="text-[11px] text-[var(--text-muted)]">单源红线 %</span>
            <input
              type="number"
              min={5}
              max={100}
              value={maxSingleSourcePct}
              onChange={(e) =>
                setMaxSingleSourcePct(Math.min(100, Math.max(5, Number(e.target.value) || 35)))
              }
              className="w-12 bg-transparent text-right outline-none"
            />
          </label>

          <button
            type="button"
            onClick={() => setViewMode(viewMode === 'business' ? 'engineering' : 'business')}
            className="inline-flex h-8 items-center gap-1 rounded-md border border-[var(--border-subtle)] bg-[var(--bg-canvas)] px-2.5 text-[11px] font-medium hover:bg-[var(--bg-surface-muted)]"
          >
            <Eye className="h-3.5 w-3.5" />
            {viewMode === 'business' ? '业务视角' : '工程审计视角'}
          </button>

          <button
            type="button"
            onClick={() => reviewMut.mutate()}
            disabled={!project || !targetRun || reviewMut.isPending}
            className="inline-flex h-8 items-center gap-1.5 rounded-md bg-[var(--accent-primary)] px-3.5 font-medium text-white hover:bg-[var(--accent-primary-hover)] disabled:opacity-50"
          >
            <SearchCheck className="h-3.5 w-3.5" />
            {reviewMut.isPending ? '正在分权审查...' : '发起四分权审查'}
          </button>
        </div>
      </section>

      {/* 未发起审查前的简要引导 */}
      {!activePacket && (
        <section className="surface-card p-6 text-xs">
          <div className="font-semibold">四角色分权审查机制说明</div>
          <div className="mt-3 grid grid-cols-1 gap-3 md:grid-cols-4">
            <div className="rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-canvas)] p-3">
              <div className="font-semibold text-[var(--accent-primary)]">1. 知识拓展</div>
              <p className="mt-1 text-[var(--text-muted)]">仅读取网络结构轮廓，提示适用协同机理与备选方案抓手。</p>
            </div>
            <div className="rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-canvas)] p-3">
              <div className="font-semibold text-[var(--accent-primary)]">2. 异常诊断</div>
              <p className="mt-1 text-[var(--text-muted)]">只看实跑指标与全链追踪统计，严分客观事实与现场待查假设。</p>
            </div>
            <div className="rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-canvas)] p-3">
              <div className="font-semibold text-amber-600">3. 规则合规（强质询）</div>
              <p className="mt-1 text-[var(--text-muted)]">对照履约底线、单源集中度与盈利底线按三段式结构核查。</p>
            </div>
            <div className="rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-canvas)] p-3">
              <div className="font-semibold text-red-600">4. 对抗式前提证伪（红军）</div>
              <p className="mt-1 text-[var(--text-muted)]">专职寻找隐含乐观假定并建议反证仿真实验，不代决策人否决。</p>
            </div>
          </div>
        </section>
      )}

      {activePacket && gate && (
        <>
          {/* 门控放行状态横幅 */}
          <section
            className={`surface-card border-l-4 p-4 ${
              isReleased
                ? 'border-l-emerald-500'
                : isReturned
                  ? 'border-l-slate-500'
                  : 'border-l-amber-500'
            }`}
          >
            <div className="flex flex-wrap items-start justify-between gap-3">
              <div className="space-y-1">
                <div className="flex items-center gap-2 text-sm font-semibold">
                  {isReleased ? (
                    <ShieldCheck className="h-5 w-5 text-emerald-500" />
                  ) : (
                    <AlertTriangle className="h-5 w-5 text-amber-500" />
                  )}
                  <span>门控状态：{gate.gate_label}</span>
                </div>
                <p className="text-xs text-[var(--text-secondary)]">{gate.blocking_reason}</p>
                <p className="text-[11px] text-[var(--text-muted)]">{gate.non_veto_statement}</p>
              </div>
              <div className="flex gap-3 text-center text-xs">
                <div className="rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-canvas)] px-3 py-1.5">
                  <div className="text-[10px] text-[var(--text-muted)]">必答质询</div>
                  <div className="num text-base font-bold text-red-500">{gate.mandatory_count}</div>
                </div>
                <div className="rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-canvas)] px-3 py-1.5">
                  <div className="text-[10px] text-[var(--text-muted)]">高危异常</div>
                  <div className="num text-base font-bold text-amber-500">{gate.anomaly_count}</div>
                </div>
                <div className="rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-canvas)] px-3 py-1.5">
                  <div className="text-[10px] text-[var(--text-muted)]">一般提示</div>
                  <div className="num text-base font-bold">{gate.warn_count}</div>
                </div>
              </div>
            </div>
          </section>

          {/* 四角色独立视图标签 */}
          <section className="surface-card p-4">
            <div className="flex flex-wrap items-center justify-between gap-2 border-b border-[var(--border-subtle)] pb-3">
              <div className="inline-flex flex-wrap rounded-lg bg-[var(--bg-surface-muted)] p-1 text-xs">
                {[
                  { id: 'anomaly', label: `异常诊断 (${activePacket.anomalies.length})`, icon: SearchCheck },
                  { id: 'compliance', label: `规则合规 (${activePacket.compliance_checks.length})`, icon: Scale },
                  { id: 'falsifier', label: `对抗式前提证伪 (${activePacket.premise_challenges.length})`, icon: Flame },
                  { id: 'knowledge', label: `知识拓展 (${activePacket.knowledge_insights.length})`, icon: BookOpen },
                ].map((t) => {
                  const Icon = t.icon
                  return (
                    <button
                      key={t.id}
                      type="button"
                      onClick={() => setRoleTab(t.id as typeof roleTab)}
                      className={`inline-flex items-center gap-1.5 rounded-md px-3 py-1 font-medium transition-colors ${
                        roleTab === t.id
                          ? 'bg-[var(--bg-surface)] text-[var(--text-primary)] shadow-xs'
                          : 'text-[var(--text-muted)]'
                      }`}
                    >
                      <Icon className="h-3.5 w-3.5" />
                      {t.label}
                    </button>
                  )
                })}
              </div>
              <span className="text-[11px] text-[var(--text-muted)]">
                各模块采用独立只读数据切片与隔离目标，彼此无共享记忆
              </span>
            </div>

            <div className="mt-4 space-y-3">
              {/* Tab 1: 异常诊断 */}
              {roleTab === 'anomaly' &&
                activePacket.anomalies.map((a) => {
                  const badge = SEVERITY_LABELS[a.severity] ?? SEVERITY_LABELS.MEDIUM
                  return (
                    <div
                      key={a.anomaly_id}
                      className="rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-canvas)] p-3.5 text-xs"
                    >
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <div className="font-semibold">{a.title}</div>
                        <span className={`rounded px-2 py-0.5 text-[11px] font-medium ${badge.cls}`}>
                          {badge.text}
                        </span>
                      </div>
                      <p className="mt-1.5 text-[var(--text-secondary)]">{a.impact_summary}</p>
                      {a.evidence_refs && a.evidence_refs.length > 0 && (
                        <div className="mt-2.5 rounded bg-[var(--bg-surface-muted)] p-2.5">
                          <div className="text-[11px] font-semibold text-[var(--text-primary)]">规则命中证据</div>
                          <ul className="mt-1 space-y-1 text-[11px] text-[var(--text-secondary)]">
                            {a.evidence_refs.map((ref) => (
                              <li key={ref.evidence_id}>
                                <span className="mono">{ref.source_field}</span>
                                {': '}{JSON.stringify(ref.observed_value)}
                              </li>
                            ))}
                          </ul>
                          <p className="mt-1 text-[11px] text-amber-700 dark:text-amber-400">
                            {a.uncertainty_note ?? '指标异常不等于根因已证实。'}
                          </p>
                        </div>
                      )}
                      <div className="mt-2.5 grid grid-cols-1 gap-3 md:grid-cols-2">
                        <div className="rounded bg-[var(--bg-surface)] p-2.5">
                          <div className="text-[11px] font-semibold text-emerald-600">已核验数据事实</div>
                          <ul className="mt-1 list-disc space-y-1 pl-4 text-[var(--text-secondary)]">
                            {a.verified_facts.map((f, idx) => (
                              <li key={idx}>{f}</li>
                            ))}
                          </ul>
                        </div>
                        <div className="rounded bg-[var(--bg-surface)] p-2.5">
                          <div className="text-[11px] font-semibold text-amber-600">待现场核查假设</div>
                          <ul className="mt-1 list-disc space-y-1 pl-4 text-[var(--text-secondary)]">
                            {a.hypotheses_to_verify.map((h, idx) => (
                              <li key={idx}>{h}</li>
                            ))}
                          </ul>
                        </div>
                      </div>
                      <div className="mt-2 text-[11px] text-[var(--accent-primary)]">
                        建议处置：{a.recommended_action}
                      </div>
                      {viewMode === 'engineering' && a.technical_detail && (
                        <div className="mono mt-2 rounded bg-[var(--bg-surface-muted)] p-2 text-[11px]">
                          技术细节：{a.technical_detail}
                        </div>
                      )}
                    </div>
                  )
                })}

              {/* Tab 2: 规则合规（三段式） */}
              {roleTab === 'compliance' &&
                activePacket.compliance_checks.map((c) => {
                  const badge = COMPLIANCE_BADGE[c.status] ?? COMPLIANCE_BADGE.WARN
                  return (
                    <div
                      key={c.rule_id}
                      className="rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-canvas)] p-3.5 text-xs"
                    >
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <div className="font-semibold">{c.rule_name}</div>
                        <div className="flex items-center gap-2">
                          <span className="text-[11px] text-[var(--text-muted)]">
                            实测：{c.observed_value_text}（标准：{c.threshold_text}）
                          </span>
                          <span className={`rounded px-2 py-0.5 text-[11px] font-medium ${badge.cls}`}>
                            {badge.text}
                          </span>
                        </div>
                      </div>
                      <div className="mt-2.5 grid grid-cols-1 gap-2.5 md:grid-cols-3">
                        <div className="rounded bg-[var(--bg-surface)] p-2.5">
                          <div className="text-[11px] font-semibold text-[var(--text-muted)]">什么时候触发</div>
                          <p className="mt-1 text-[var(--text-secondary)]">{c.when_triggered}</p>
                        </div>
                        <div className="rounded bg-[var(--bg-surface)] p-2.5">
                          <div className="text-[11px] font-semibold text-[var(--text-muted)]">系统会做什么</div>
                          <p className="mt-1 text-[var(--text-secondary)]">{c.system_action}</p>
                        </div>
                        <div className="rounded bg-[var(--bg-surface)] p-2.5">
                          <div className="text-[11px] font-semibold text-[var(--text-muted)]">现场怎么处理</div>
                          <p className="mt-1 text-[var(--text-secondary)]">{c.field_guidance}</p>
                        </div>
                      </div>
                      {viewMode === 'engineering' && c.technical_detail && (
                        <div className="mono mt-2 rounded bg-[var(--bg-surface-muted)] p-2 text-[11px]">
                          技术细节：{c.technical_detail}
                        </div>
                      )}
                    </div>
                  )
                })}

              {/* Tab 3: 对抗式前提证伪（红军） */}
              {roleTab === 'falsifier' &&
                (activePacket.premise_challenges.length === 0 ? (
                  <p className="text-xs text-[var(--text-muted)]">
                    当前运行参数未触发隐含脆弱前提攻击点。
                  </p>
                ) : (
                  activePacket.premise_challenges.map((p) => {
                    const badge = SEVERITY_LABELS[p.severity] ?? SEVERITY_LABELS.HIGH
                    return (
                      <div
                        key={p.challenge_id}
                        className="rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-canvas)] p-3.5 text-xs"
                      >
                        <div className="flex flex-wrap items-center justify-between gap-2">
                          <div className="flex items-center gap-2 font-semibold">
                            <Flame className="h-4 w-4 text-red-500" />
                            <span>{p.title}</span>
                          </div>
                          <div className="flex items-center gap-2">
                            {p.mandatory_challenge && (
                              <span className="rounded bg-red-500/15 px-2 py-0.5 text-[11px] font-medium text-red-600">
                                门控必答质询
                              </span>
                            )}
                            <span className={`rounded px-2 py-0.5 text-[11px] font-medium ${badge.cls}`}>
                              {badge.text}
                            </span>
                          </div>
                        </div>
                        <div className="mt-2 space-y-1.5 text-[var(--text-secondary)]">
                          <p>
                            <span className="font-semibold">隐含脆弱前提：</span>
                            {p.implicit_assumption}
                          </p>
                          <p>
                            <span className="font-semibold">反证证据：</span>
                            {p.falsification_evidence}
                          </p>
                          <p>
                            <span className="font-semibold">前提失效后果：</span>
                            {p.failure_consequence}
                          </p>
                        </div>
                        <div className="mt-2.5 flex flex-wrap items-center justify-between gap-2 rounded bg-[var(--bg-surface)] p-2.5">
                          <span className="text-[11px] text-[var(--text-secondary)]">{p.suggested_experiment}</span>
                          <button
                            type="button"
                            onClick={() => {
                              // Phase 1：车间类验证入口已并入 S&OP（NO）代表周标定，其余按原目标跳转
                              setActiveNav(p.suggested_nav_target === 'shopfloor' ? 'sop' : p.suggested_nav_target)
                            }}
                            className="shrink-0 rounded border border-[var(--accent-primary)] px-2.5 py-1 text-[11px] font-medium text-[var(--accent-primary)] hover:bg-[var(--accent-primary-soft)]"
                          >
                            前往验证实验
                          </button>
                        </div>
                        {viewMode === 'engineering' && p.technical_detail && (
                          <div className="mono mt-2 rounded bg-[var(--bg-surface-muted)] p-2 text-[11px]">
                            技术细节：{p.technical_detail}
                          </div>
                        )}
                      </div>
                    )
                  })
                ))}

              {/* Tab 4: 知识拓展 */}
              {roleTab === 'knowledge' &&
                activePacket.knowledge_insights.map((k) => (
                  <div
                    key={k.insight_id}
                    className="rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-canvas)] p-3.5 text-xs"
                  >
                    <div className="flex items-center justify-between gap-2">
                      <span className="font-semibold">{k.title}</span>
                      <span className="rounded bg-[var(--accent-primary-soft)] px-2 py-0.5 text-[11px] text-[var(--accent-primary)]">
                        {k.domain_tag}
                      </span>
                    </div>
                    <p className="mt-1.5 text-[var(--text-secondary)]">{k.mechanism_explanation}</p>
                    <div className="mt-2 text-[11px] text-[var(--text-muted)]">适用依据：{k.applicable_evidence}</div>
                    <ul className="mt-2 list-disc space-y-1 pl-4 text-[11px] text-[var(--text-secondary)]">
                      {k.candidate_levers.map((lv, idx) => (
                        <li key={idx}>{lv}</li>
                      ))}
                    </ul>
                  </div>
                ))}
            </div>
          </section>

          {/* 工程审计视角：四角色隔离审计凭证 */}
          {viewMode === 'engineering' && (
            <section className="surface-card p-4">
              <div className="border-b border-[var(--border-subtle)] pb-2">
                <h3 className="text-sm font-semibold">工程审计视角 · 四角色隔离证据切片指纹</h3>
              </div>
              <div className="mt-3 grid grid-cols-1 gap-3 md:grid-cols-2">
                {activePacket.isolation_audits.map((au) => (
                  <div
                    key={au.role_id}
                    className="rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-canvas)] p-3 text-[11px]"
                  >
                    <div className="font-semibold">{au.role_title}</div>
                    <div className="mt-1 text-[var(--text-muted)]">{au.objective}</div>
                    <div className="mono mt-2">
                      SHA-256: {au.slice_sha256}（{au.slice_bytes} bytes）
                    </div>
                    <div className="mt-1 text-[var(--text-secondary)]">
                      可见白名单：{au.allowed_fields.join(', ')}
                    </div>
                    <div className="mt-1 text-red-500">
                      屏蔽隔离字段：{au.blocked_fields.join(', ')}
                    </div>
                  </div>
                ))}
              </div>
            </section>
          )}

          {/* 强制质询与人类权责签批面板 */}
          <section className="surface-card p-4">
            <div className="flex items-center gap-2 border-b border-[var(--border-subtle)] pb-2.5">
              <FileCheck2 className="h-4 w-4 text-[var(--accent-primary)]" />
              <h3 className="text-sm font-semibold">强制质询回应与商业决策责任签批</h3>
            </div>

            {activePacket.mandatory_challenges.length > 0 && (
              <div className="mt-3 space-y-3">
                {activePacket.mandatory_challenges.map((ch, idx) => {
                  const cur = responsesMap[ch.challenge_id] ?? { stance: 'ACCEPT_RISK', text: '' }
                  return (
                    <div
                      key={ch.challenge_id}
                      className="rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-canvas)] p-3 text-xs"
                    >
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <span className="font-semibold">
                          必答质询 #{idx + 1}（{ch.source_label}）：{ch.title}
                        </span>
                      </div>
                      <p className="mt-1 text-[var(--text-secondary)]">核查问题：{ch.question}</p>
                      <div className="mt-2 flex flex-col gap-2 md:flex-row">
                        <select
                          value={cur.stance}
                          onChange={(e) =>
                            setResponsesMap({
                              ...responsesMap,
                              [ch.challenge_id]: {
                                ...cur,
                                stance: e.target.value as GovernanceChallengeResponseItem['stance'],
                              },
                            })
                          }
                          className="h-8 rounded border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-2 text-xs"
                        >
                          <option value="ACCEPT_RISK">知晓风险并承担执行后果</option>
                          <option value="MITIGATE_BEFORE_EXEC">执行前已安排线下兜底措施</option>
                          <option value="DISAGREE_WITH_EVIDENCE">结合业务实情不采纳该前提攻击</option>
                        </select>
                        <input
                          type="text"
                          placeholder="请填写针对该项质询的具体处置说明或实证依据..."
                          value={cur.text}
                          onChange={(e) =>
                            setResponsesMap({
                              ...responsesMap,
                              [ch.challenge_id]: { ...cur, text: e.target.value },
                            })
                          }
                          className="h-8 flex-1 rounded border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-2.5 text-xs"
                        />
                      </div>
                    </div>
                  )
                })}
              </div>
            )}

            <div className="mt-4 grid grid-cols-1 gap-3 rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-canvas)] p-3 text-xs md:grid-cols-3">
              <label>
                <span className="text-[11px] text-[var(--text-muted)]">最终决策态度</span>
                <select
                  value={decision}
                  onChange={(e) => setDecision(e.target.value as GovernanceSignOffDecision)}
                  className="mt-1 h-8 w-full rounded border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-2"
                >
                  <option value="APPROVE_WITH_RISK">确认风险并签批放行</option>
                  <option value="RETURN_FOR_REVISION">退回修订方案</option>
                  <option value="REQUEST_STRESS_TEST">暂缓放行，先做压力测试</option>
                </select>
              </label>
              <label>
                <span className="text-[11px] text-[var(--text-muted)]">签批人姓名</span>
                <input
                  type="text"
                  placeholder="例如：张总监"
                  value={deciderName}
                  onChange={(e) => setDeciderName(e.target.value)}
                  className="mt-1 h-8 w-full rounded border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-2"
                />
              </label>
              <label>
                <span className="text-[11px] text-[var(--text-muted)]">岗位角色</span>
                <input
                  type="text"
                  value={deciderRole}
                  onChange={(e) => setDeciderRole(e.target.value)}
                  className="mt-1 h-8 w-full rounded border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-2"
                />
              </label>
              <label className="md:col-span-3">
                <span className="text-[11px] text-[var(--text-muted)]">决策依据说明</span>
                <input
                  type="text"
                  placeholder="简述放行、退回或先压测的商业判断依据..."
                  value={rationale}
                  onChange={(e) => setRationale(e.target.value)}
                  className="mt-1 h-8 w-full rounded border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-2"
                />
              </label>
              {decision === 'APPROVE_WITH_RISK' && (
                <label className="md:col-span-3">
                  <span className="text-[11px] text-[var(--text-muted)]">失败代价承担声明（责权利对等）</span>
                  <input
                    type="text"
                    placeholder="明确若上述风险发生时由哪方承担对应缺货/违约/加班费用后果..."
                    value={riskStatement}
                    onChange={(e) => setRiskStatement(e.target.value)}
                    className="mt-1 h-8 w-full rounded border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-2"
                  />
                </label>
              )}
              <div className="flex justify-end md:col-span-3">
                <button
                  type="button"
                  onClick={() => signoffMut.mutate()}
                  disabled={signoffMut.isPending || !deciderName.trim() || !rationale.trim()}
                  className="inline-flex h-8 items-center gap-1.5 rounded-md bg-[var(--accent-primary)] px-4 font-medium text-white hover:bg-[var(--accent-primary-hover)] disabled:opacity-50"
                >
                  <CheckCircle2 className="h-3.5 w-3.5" />
                  {signoffMut.isPending ? '正在写入签批台账...' : '提交签批决定'}
                </button>
              </div>
            </div>

            {activePacket.signoffs.length > 0 && (
              <div className="mt-4 space-y-2">
                <div className="text-xs font-semibold">已归档签批审计回执</div>
                {activePacket.signoffs.map((s) => (
                  <div
                    key={s.signoff_id}
                    className="rounded border border-[var(--border-subtle)] bg-[var(--bg-canvas)] p-2.5 text-xs"
                  >
                    <div className="flex flex-wrap items-center justify-between gap-2 font-medium">
                      <span>
                        {s.decision_label} · {s.decider_name}（{s.decider_role}）
                      </span>
                      <span className="text-[11px] text-[var(--text-muted)]">{s.created_at}</span>
                    </div>
                    <div className="mt-1 text-[var(--text-secondary)]">决策理由：{s.rationale}</div>
                    {s.accepted_risk_statement && (
                      <div className="mt-0.5 text-[11px] text-amber-600">
                        责任声明：{s.accepted_risk_statement}
                      </div>
                    )}
                  </div>
                ))}
              </div>
            )}
          </section>
        </>
      )}

      {/* 历史审查列表折叠区 */}
      <section className="surface-card p-4">
        <button
          type="button"
          onClick={() => setHistoryOpen(!historyOpen)}
          className="flex w-full items-center justify-between text-xs font-semibold"
        >
          <span>历史分权审查与门控留痕台账（{historyQuery.data?.reviews.length ?? 0} 条）</span>
          {historyOpen ? <ChevronUp className="h-4 w-4" /> : <ChevronDown className="h-4 w-4" />}
        </button>
        {historyOpen && (
          <div className="mt-3 overflow-x-auto">
            <table className="w-full text-xs">
              <thead>
                <tr className="border-b border-[var(--border-subtle)] text-[var(--text-muted)]">
                  <th className="py-1.5 text-left font-semibold">审查时间</th>
                  <th className="py-1.5 text-left font-semibold">场景与方案</th>
                  <th className="py-1.5 text-left font-semibold">门控状态</th>
                  <th className="py-1.5 text-right font-semibold">必答质询</th>
                  <th className="py-1.5 text-right font-semibold">签批次数</th>
                  <th className="py-1.5 text-right font-semibold">操作</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-[var(--border-subtle)]">
                {(historyQuery.data?.reviews ?? []).map((item) => (
                  <tr key={item.review_id}>
                    <td className="py-1.5 text-[var(--text-muted)]">{item.created_at ?? '-'}</td>
                    <td className="py-1.5">{item.scenario_id}</td>
                    <td className="py-1.5">{item.gate_label}</td>
                    <td className="num py-1.5 text-right">{item.mandatory_challenges_count}</td>
                    <td className="num py-1.5 text-right">{item.signoffs_count}</td>
                    <td className="py-1.5 text-right">
                      <button
                        type="button"
                        onClick={() => loadReviewMut.mutate(item.review_id)}
                        className="text-[var(--accent-primary)] hover:underline"
                      >
                        调阅详情
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>
    </div>
  )
}
