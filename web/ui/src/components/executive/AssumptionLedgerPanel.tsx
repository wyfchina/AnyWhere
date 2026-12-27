import { Plus, Trash2 } from 'lucide-react'
import type { AssumptionGateDecision, HeadlessValidationReport } from '../../api/types'
import {
  AOP_METRIC_META,
  ASSUMPTION_SCOPE_LABEL,
  ASSUMPTION_TYPE_LABEL,
  ASSUMPTION_TYPE_SCOPES,
  INCLUSION_TYPE_LABEL,
  OBJECTIVE_MODE_LABEL,
  assumptionGateGuidance,
  businessText,
  formatDateTime,
  issueLocationText,
} from './executiveLabels'
import { AOP_METRICS, nextDraftKey, type ExecutiveMode, type LedgerDraft } from './executiveState'
import { TechDetails } from './TechDetails'

export interface AssumptionLedgerPanelProps {
  mode: ExecutiveMode
  assumptionSetId: string
  onAssumptionSetIdChange: (value: string) => void
  draft: LedgerDraft
  onDraftChange: (next: LedgerDraft) => void
  siteOptions: string[]
  gate: AssumptionGateDecision | null
  report: HeadlessValidationReport | null
  versionHash: string | null
  dirty: boolean
  busy: { validate: boolean; save: boolean; load: boolean; confirm: boolean }
  onValidate: () => void
  onSave: () => void
  onLoad: () => void
  onConfirm: () => void
}

function gateBadge(gate: AssumptionGateDecision | null): { text: string; tone: string; note: string } {
  if (!gate) {
    return {
      text: '尚未保存',
      tone: 'var(--text-muted)',
      note: '台账内容还没有写入工程库；先「校验」或「保存到工程库」。',
    }
  }
  if (gate.passed) {
    return {
      text: '已确认，可用于正式流程',
      tone: 'var(--positive)',
      note: gate.message,
    }
  }
  if (gate.reason_code === 'NOT_CONFIRMED') {
    return { text: '未确认', tone: 'var(--warning)', note: gate.message }
  }
  if (gate.reason_code === 'DATA_CHANGED') {
    return { text: '确认后已改动，需重新确认', tone: 'var(--danger)', note: gate.message }
  }
  return { text: '存在校验错误', tone: 'var(--danger)', note: gate.message }
}

export function AssumptionLedgerPanel({
  mode,
  assumptionSetId,
  onAssumptionSetIdChange,
  draft,
  onDraftChange,
  siteOptions,
  gate,
  report,
  versionHash,
  dirty,
  busy,
  onValidate,
  onSave,
  onLoad,
  onConfirm,
}: AssumptionLedgerPanelProps) {
  const badge = gateBadge(gate)
  const guidance = assumptionGateGuidance(gate ? gate.reason_code : 'UNSAVED')
  const errors = (report?.issues ?? []).filter((issue) => issue.severity === 'ERROR')
  const warnings = (report?.issues ?? []).filter((issue) => issue.severity !== 'ERROR')

  return (
    <section className="surface-card p-4">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h3 className="text-sm font-semibold text-[var(--text-primary)]">
            ① 商业假设台账与 AOP 目标
          </h3>
          <p className="mt-0.5 text-xs text-[var(--text-muted)]">
            改完假设先「校验」再「保存到工程库」；正式批跑、正式缺口与正式简报都要求先「确认假设集版本」。
          </p>
        </div>
        <div className="text-right">
          <span
            className="inline-block rounded-full px-2.5 py-1 text-xs font-medium"
            style={{ background: 'var(--bg-surface-muted)', color: badge.tone }}
          >
            版本状态：{badge.text}
          </span>
          {dirty ? (
            <div className="mt-1 text-[11px] text-[var(--warning)]">
              表单有改动尚未保存，保存后需要重新确认版本
            </div>
          ) : null}
        </div>
      </div>

      {/* 门禁三段式说明 */}
      <div className="mt-3 grid gap-2 rounded-[var(--radius-sm)] bg-[var(--bg-surface-muted)] p-3 text-xs text-[var(--text-secondary)] md:grid-cols-3">
        <div>
          <div className="font-medium text-[var(--text-primary)]">什么时候触发</div>
          <div className="mt-0.5">{guidance.when}</div>
        </div>
        <div>
          <div className="font-medium text-[var(--text-primary)]">系统会做什么</div>
          <div className="mt-0.5">{guidance.action}</div>
        </div>
        <div>
          <div className="font-medium text-[var(--text-primary)]">现场怎么处理</div>
          <div className="mt-0.5">{guidance.handling}</div>
        </div>
      </div>

      {/* 头信息 */}
      <div className="mt-3 grid gap-3 md:grid-cols-3">
        <label className="text-xs text-[var(--text-secondary)]">
          假设集编码
          <input
            className="mt-1 w-full rounded-[var(--radius-sm)] border border-[var(--border-subtle)] px-2 py-1 text-xs"
            value={assumptionSetId}
            onChange={(event) => onAssumptionSetIdChange(event.target.value)}
            placeholder="例如 AS-1"
          />
        </label>
        <label className="text-xs text-[var(--text-secondary)]">
          假设集名称
          <input
            className="mt-1 w-full rounded-[var(--radius-sm)] border border-[var(--border-subtle)] px-2 py-1 text-xs"
            value={draft.name}
            onChange={(event) => onDraftChange({ ...draft, name: event.target.value })}
          />
        </label>
        <label className="text-xs text-[var(--text-secondary)]">
          口径说明（选填）
          <input
            className="mt-1 w-full rounded-[var(--radius-sm)] border border-[var(--border-subtle)] px-2 py-1 text-xs"
            value={draft.description}
            onChange={(event) => onDraftChange({ ...draft, description: event.target.value })}
            placeholder="如：2027 年度经营假设评审稿"
          />
        </label>
      </div>

      {/* 乘子类假设 */}
      <div className="mt-4">
        <div className="flex items-center justify-between">
          <div className="text-xs font-medium text-[var(--text-primary)]">
            价格 / 需求 / 关税假设（乘子类）
          </div>
          <button
            type="button"
            className="inline-flex items-center gap-1 rounded-[var(--radius-sm)] border border-[var(--border-subtle)] px-2 py-1 text-[11px] text-[var(--text-secondary)] hover:bg-[var(--bg-surface-hover)]"
            onClick={() =>
              onDraftChange({
                ...draft,
                assumptions: [
                  ...draft.assumptions,
                  {
                    key: nextDraftKey('assumption'),
                    assumption_type: 'RAW_MATERIAL_PRICE',
                    scope: 'GLOBAL',
                    target_id: '*',
                    multiplier: '1.00',
                    note: '',
                  },
                ],
              })
            }
          >
            <Plus className="h-3 w-3" /> 添加一条
          </button>
        </div>
        <div className="mt-2 overflow-x-auto">
          <table className="w-full text-left text-xs">
            <thead className="text-[var(--text-muted)]">
              <tr>
                <th className="py-1 pr-2">假设类型</th>
                <th className="py-1 pr-2">作用域</th>
                <th className="py-1 pr-2">作用目标</th>
                <th className="py-1 pr-2">乘子</th>
                <th className="py-1 pr-2">备注</th>
                <th className="py-1" />
              </tr>
            </thead>
            <tbody>
              {draft.assumptions.map((row) => {
                const scopes = ASSUMPTION_TYPE_SCOPES[row.assumption_type] ?? ['GLOBAL']
                return (
                  <tr key={row.key} className="border-t border-[var(--border-subtle)]">
                    <td className="py-1 pr-2">
                      <select
                        className="rounded-[var(--radius-sm)] border border-[var(--border-subtle)] px-1.5 py-1"
                        value={row.assumption_type}
                        onChange={(event) => {
                          const nextType = event.target.value
                          const nextScopes = ASSUMPTION_TYPE_SCOPES[nextType] ?? ['GLOBAL']
                          onDraftChange({
                            ...draft,
                            assumptions: draft.assumptions.map((item) =>
                              item.key === row.key
                                ? {
                                    ...item,
                                    assumption_type: nextType,
                                    scope: nextScopes.includes(item.scope)
                                      ? item.scope
                                      : nextScopes[0],
                                    target_id:
                                      nextScopes[0] === 'GLOBAL' ? '*' : item.target_id,
                                  }
                                : item,
                            ),
                          })
                        }}
                      >
                        {Object.entries(ASSUMPTION_TYPE_LABEL).map(([value, label]) => (
                          <option key={value} value={value}>
                            {label}
                          </option>
                        ))}
                      </select>
                    </td>
                    <td className="py-1 pr-2">
                      <select
                        className="rounded-[var(--radius-sm)] border border-[var(--border-subtle)] px-1.5 py-1"
                        value={row.scope}
                        onChange={(event) =>
                          onDraftChange({
                            ...draft,
                            assumptions: draft.assumptions.map((item) =>
                              item.key === row.key
                                ? {
                                    ...item,
                                    scope: event.target.value,
                                    target_id:
                                      event.target.value === 'GLOBAL' ? '*' : item.target_id,
                                  }
                                : item,
                            ),
                          })
                        }
                      >
                        {scopes.map((scope) => (
                          <option key={scope} value={scope}>
                            {ASSUMPTION_SCOPE_LABEL[scope] ?? scope}
                          </option>
                        ))}
                      </select>
                    </td>
                    <td className="py-1 pr-2">
                      <input
                        className="w-28 rounded-[var(--radius-sm)] border border-[var(--border-subtle)] px-1.5 py-1"
                        value={row.target_id}
                        onChange={(event) =>
                          onDraftChange({
                            ...draft,
                            assumptions: draft.assumptions.map((item) =>
                              item.key === row.key
                                ? { ...item, target_id: event.target.value }
                                : item,
                            ),
                          })
                        }
                        placeholder={row.scope === 'GLOBAL' ? '填 *' : '物料或期序'}
                      />
                    </td>
                    <td className="py-1 pr-2">
                      <input
                        className="w-20 rounded-[var(--radius-sm)] border border-[var(--border-subtle)] px-1.5 py-1"
                        value={row.multiplier}
                        onChange={(event) =>
                          onDraftChange({
                            ...draft,
                            assumptions: draft.assumptions.map((item) =>
                              item.key === row.key
                                ? { ...item, multiplier: event.target.value }
                                : item,
                            ),
                          })
                        }
                      />
                    </td>
                    <td className="py-1 pr-2">
                      <input
                        className="w-36 rounded-[var(--radius-sm)] border border-[var(--border-subtle)] px-1.5 py-1"
                        value={row.note}
                        onChange={(event) =>
                          onDraftChange({
                            ...draft,
                            assumptions: draft.assumptions.map((item) =>
                              item.key === row.key ? { ...item, note: event.target.value } : item,
                            ),
                          })
                        }
                      />
                    </td>
                    <td className="py-1">
                      <button
                        type="button"
                        aria-label="删除这条假设"
                        className="text-[var(--text-muted)] hover:text-[var(--danger)]"
                        onClick={() =>
                          onDraftChange({
                            ...draft,
                            assumptions: draft.assumptions.filter((item) => item.key !== row.key),
                          })
                        }
                      >
                        <Trash2 className="h-3.5 w-3.5" />
                      </button>
                    </td>
                  </tr>
                )
              })}
            </tbody>
          </table>
        </div>
      </div>

      {/* 候选站点取舍 */}
      <div className="mt-4">
        <div className="flex items-center justify-between">
          <div className="text-xs font-medium text-[var(--text-primary)]">候选站点取舍</div>
          <button
            type="button"
            className="inline-flex items-center gap-1 rounded-[var(--radius-sm)] border border-[var(--border-subtle)] px-2 py-1 text-[11px] text-[var(--text-secondary)] hover:bg-[var(--bg-surface-hover)]"
            onClick={() =>
              onDraftChange({
                ...draft,
                siteStates: [
                  ...draft.siteStates,
                  {
                    key: nextDraftKey('site'),
                    site_id: siteOptions[0] ?? '',
                    inclusion_type: 'CONSIDER',
                    initially_open: '',
                    note: '',
                  },
                ],
              })
            }
          >
            <Plus className="h-3 w-3" /> 添加站点
          </button>
        </div>
        {draft.siteStates.length === 0 ? (
          <div className="mt-1 text-[11px] text-[var(--text-muted)]">
            未设置站点取舍：本次不改写任何站点的开闭口径。
          </div>
        ) : (
          <div className="mt-2 overflow-x-auto">
            <table className="w-full text-left text-xs">
              <thead className="text-[var(--text-muted)]">
                <tr>
                  <th className="py-1 pr-2">站点</th>
                  <th className="py-1 pr-2">取舍</th>
                  <th className="py-1 pr-2">初始开闭</th>
                  <th className="py-1 pr-2">备注</th>
                  <th className="py-1" />
                </tr>
              </thead>
              <tbody>
                {draft.siteStates.map((row) => (
                  <tr key={row.key} className="border-t border-[var(--border-subtle)]">
                    <td className="py-1 pr-2">
                      <input
                        list="executive-site-options"
                        className="w-28 rounded-[var(--radius-sm)] border border-[var(--border-subtle)] px-1.5 py-1"
                        value={row.site_id}
                        onChange={(event) =>
                          onDraftChange({
                            ...draft,
                            siteStates: draft.siteStates.map((item) =>
                              item.key === row.key
                                ? { ...item, site_id: event.target.value }
                                : item,
                            ),
                          })
                        }
                      />
                    </td>
                    <td className="py-1 pr-2">
                      <select
                        className="rounded-[var(--radius-sm)] border border-[var(--border-subtle)] px-1.5 py-1"
                        value={row.inclusion_type}
                        onChange={(event) =>
                          onDraftChange({
                            ...draft,
                            siteStates: draft.siteStates.map((item) =>
                              item.key === row.key
                                ? { ...item, inclusion_type: event.target.value }
                                : item,
                            ),
                          })
                        }
                      >
                        {Object.entries(INCLUSION_TYPE_LABEL).map(([value, label]) => (
                          <option key={value} value={value}>
                            {label}
                          </option>
                        ))}
                      </select>
                    </td>
                    <td className="py-1 pr-2">
                      <select
                        className="rounded-[var(--radius-sm)] border border-[var(--border-subtle)] px-1.5 py-1"
                        value={row.initially_open}
                        onChange={(event) =>
                          onDraftChange({
                            ...draft,
                            siteStates: draft.siteStates.map((item) =>
                              item.key === row.key
                                ? {
                                    ...item,
                                    initially_open: event.target.value as '' | 'true' | 'false',
                                  }
                                : item,
                            ),
                          })
                        }
                      >
                        <option value="">不改写库内状态</option>
                        <option value="true">期初开启</option>
                        <option value="false">期初关闭</option>
                      </select>
                    </td>
                    <td className="py-1 pr-2">
                      <input
                        className="w-36 rounded-[var(--radius-sm)] border border-[var(--border-subtle)] px-1.5 py-1"
                        value={row.note}
                        onChange={(event) =>
                          onDraftChange({
                            ...draft,
                            siteStates: draft.siteStates.map((item) =>
                              item.key === row.key ? { ...item, note: event.target.value } : item,
                            ),
                          })
                        }
                      />
                    </td>
                    <td className="py-1">
                      <button
                        type="button"
                        aria-label="删除这个站点"
                        className="text-[var(--text-muted)] hover:text-[var(--danger)]"
                        onClick={() =>
                          onDraftChange({
                            ...draft,
                            siteStates: draft.siteStates.filter((item) => item.key !== row.key),
                          })
                        }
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
        <datalist id="executive-site-options">
          {siteOptions.map((siteId) => (
            <option key={siteId} value={siteId} />
          ))}
        </datalist>
      </div>

      {/* 运行口径 + AOP */}
      <div className="mt-4 grid gap-4 md:grid-cols-2">
        <div>
          <div className="text-xs font-medium text-[var(--text-primary)]">运行口径参数</div>
          <div className="mt-2 grid gap-2">
            <label className="text-xs text-[var(--text-secondary)]">
              库存资金成本年化率（留空 = 不覆盖）
              <input
                className="mt-1 w-full rounded-[var(--radius-sm)] border border-[var(--border-subtle)] px-2 py-1 text-xs"
                value={draft.wacc}
                onChange={(event) => onDraftChange({ ...draft, wacc: event.target.value })}
                placeholder="例如 0.08"
              />
            </label>
            <label className="text-xs text-[var(--text-secondary)]">
              经营目标模式（留空 = 不覆盖）
              <select
                className="mt-1 w-full rounded-[var(--radius-sm)] border border-[var(--border-subtle)] px-2 py-1 text-xs"
                value={draft.objectiveMode}
                onChange={(event) =>
                  onDraftChange({ ...draft, objectiveMode: event.target.value })
                }
              >
                <option value="">不覆盖</option>
                {Object.entries(OBJECTIVE_MODE_LABEL).map(([value, label]) => (
                  <option key={value} value={value}>
                    {label}
                  </option>
                ))}
              </select>
            </label>
          </div>
        </div>
        <div>
          <div className="text-xs font-medium text-[var(--text-primary)]">AOP 经营目标</div>
          <div className="mt-2 grid gap-2">
            {AOP_METRICS.map((metric) => {
              const meta = AOP_METRIC_META[metric]
              return (
                <label key={metric} className="text-xs text-[var(--text-secondary)]">
                  {meta.label}（{meta.unit}）— {meta.hint}
                  <input
                    className="mt-1 w-full rounded-[var(--radius-sm)] border border-[var(--border-subtle)] px-2 py-1 text-xs"
                    value={draft.aop[metric]}
                    onChange={(event) =>
                      onDraftChange({
                        ...draft,
                        aop: { ...draft.aop, [metric]: event.target.value },
                      })
                    }
                    placeholder="留空 = 不设目标、不判定"
                  />
                </label>
              )
            })}
          </div>
        </div>
      </div>

      {/* 操作 */}
      <div className="mt-4 flex flex-wrap items-center gap-2">
        <button
          type="button"
          onClick={onValidate}
          disabled={busy.validate}
          className="rounded-[var(--radius-sm)] border border-[var(--border-subtle)] px-3 py-1.5 text-xs text-[var(--text-secondary)] hover:bg-[var(--bg-surface-hover)] disabled:opacity-50"
        >
          {busy.validate ? '校验中…' : '校验（不写库）'}
        </button>
        <button
          type="button"
          onClick={onSave}
          disabled={busy.save || mode === 'sandbox'}
          className="rounded-[var(--radius-sm)] border border-[var(--border-subtle)] px-3 py-1.5 text-xs text-[var(--text-secondary)] hover:bg-[var(--bg-surface-hover)] disabled:opacity-50"
        >
          {busy.save ? '保存中…' : '保存到工程库'}
        </button>
        <button
          type="button"
          onClick={onLoad}
          disabled={busy.load || mode === 'sandbox'}
          className="rounded-[var(--radius-sm)] border border-[var(--border-subtle)] px-3 py-1.5 text-xs text-[var(--text-secondary)] hover:bg-[var(--bg-surface-hover)] disabled:opacity-50"
        >
          {busy.load ? '读取中…' : '读取已保存版本'}
        </button>
        <button
          type="button"
          onClick={onConfirm}
          disabled={busy.confirm || mode === 'sandbox'}
          className="rounded-[var(--radius-sm)] bg-[var(--accent-primary)] px-3 py-1.5 text-xs text-white hover:bg-[var(--accent-primary-hover)] disabled:opacity-50"
        >
          {busy.confirm ? '确认中…' : '确认假设集版本'}
        </button>
      </div>
      {mode === 'sandbox' ? (
        <div className="mt-2 text-[11px] text-[var(--warning)]">
          沙盘模式下台账不写入工程库，也不做版本确认；需要正式流程请切回「正式模式」。
        </div>
      ) : null}

      {/* 后端判定与校验问题 */}
      {gate ? (
        <div className="mt-3 text-xs text-[var(--text-secondary)]">
          <div>后端判定：{businessText(gate.message)}</div>
          <TechDetails>
            <div>当前版本哈希：{gate.version_hash}</div>
            <div>已确认版本哈希：{gate.confirmed_version_hash ?? '无'}</div>
            <div>确认时间：{formatDateTime(gate.confirmed_at)}</div>
            <div>校验错误 / 警告：{gate.error_count} / {gate.warning_count}</div>
          </TechDetails>
        </div>
      ) : null}
      {versionHash && !gate ? (
        <div className="mt-3 text-xs text-[var(--text-secondary)]">
          沙盘校验通过（未写库）。
          <TechDetails>
            <div>沙盘版本哈希：{versionHash}</div>
          </TechDetails>
        </div>
      ) : null}

      {errors.length > 0 ? (
        <div className="mt-3 rounded-[var(--radius-sm)] bg-[var(--danger-soft)] p-3 text-xs">
          <div className="font-medium text-[var(--danger)]">
            校验问题（{errors.length} 项，系统已阻断保存与确认）
          </div>
          <ul className="mt-1.5 space-y-1.5 text-[var(--text-secondary)]">
            {errors.map((issue, index) => (
              <li key={`${issue.table}-${issue.row_id}-${issue.field}-${index}`}>
                <span className="font-medium text-[var(--text-primary)]">
                  {issueLocationText(issue)}
                </span>
                ：{businessText(issue.message)}
                {issue.hint ? (
                  <span className="text-[var(--text-muted)]">（{businessText(issue.hint)}）</span>
                ) : null}
              </li>
            ))}
          </ul>
        </div>
      ) : null}
      {warnings.length > 0 ? (
        <div className="mt-2 rounded-[var(--radius-sm)] bg-[var(--warning-soft)] p-3 text-xs">
          <div className="font-medium text-[var(--warning)]">校验提醒（{warnings.length} 项，不阻断）</div>
          <ul className="mt-1 space-y-1 text-[var(--text-secondary)]">
            {warnings.map((issue, index) => (
              <li key={`${issue.table}-${issue.row_id}-${issue.field}-w-${index}`}>
                {issueLocationText(issue)}：{businessText(issue.message)}
              </li>
            ))}
          </ul>
        </div>
      ) : null}
    </section>
  )
}
