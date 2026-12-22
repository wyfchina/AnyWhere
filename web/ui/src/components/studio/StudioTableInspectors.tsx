import { useMemo, useState, type ReactNode } from 'react'
import type { ReferenceItem, TableColumnSchema, TableMeta } from '../../api/types'
import { CAPABILITY_META } from './studioNav'
import { boolToken, isColumnRequired } from './studioUtils'

/** 跨表辅助数据（前端辅助预检用，未加载时为 null）。 */
export interface StudioCrossData {
  transport_lanes: Array<Record<string, unknown>>
  inventory_policies: Array<Record<string, unknown>>
  demand_orders: Array<Record<string, unknown>>
  bom: Array<Record<string, unknown>>
  supply_edges: Array<Record<string, unknown>>
  manufacturing_edges: Array<Record<string, unknown>>
}

export interface InspectorProps {
  tableName: string
  row: Record<string, unknown> | null
  schemaByName: Map<string, TableColumnSchema>
  tableMeta: TableMeta | null
  referenceItems: Record<string, ReferenceItem[]>
  viewMode: 'business' | 'engineering'
  editable: boolean
  workdaysPerWeek: number
  crossData: StudioCrossData | null
  onChangeField: (field: string, next: string) => void
  onJumpToTable: (tableName: string, filterText?: string) => void
}

const num = (value: unknown): number | null => {
  if (value === null || value === undefined || value === '') return null
  const parsed = Number(value)
  return Number.isFinite(parsed) ? parsed : null
}

const text = (value: unknown): string =>
  value === null || value === undefined ? '' : String(value)

/** 业务视角用中文业务名，工程视角直出规范列名（规格 §2 双视角） */
function labelOf(
  field: string,
  schemaByName: Map<string, TableColumnSchema>,
  viewMode: 'business' | 'engineering',
): string {
  if (viewMode === 'engineering') return field
  return schemaByName.get(field)?.display_name ?? field
}

function Section({ title, children }: { title: string; children: ReactNode }) {
  return (
    <div className="space-y-1.5 border-t border-[var(--border-subtle)] pt-2">
      <div className="text-[11px] font-semibold text-[var(--text-secondary)]">{title}</div>
      {children}
    </div>
  )
}

function Field({
  label,
  field,
  row,
  schemaByName,
  editable,
  onChangeField,
  highlight,
}: {
  label?: string
  field: string
  row: Record<string, unknown>
  schemaByName: Map<string, TableColumnSchema>
  editable: boolean
  onChangeField: (field: string, next: string) => void
  highlight?: boolean
}) {
  const meta = schemaByName.get(field)
  const value = text(row[field])
  const readOnly = !editable || meta?.editable === false
  const isBool = meta?.dtype === 'bool'
  return (
    <label className="block text-[11px]">
      <span className="flex items-center gap-1 text-[var(--text-muted)]">
        {label ?? meta?.display_name ?? field}
        {meta?.unit ? `（${meta.unit}）` : ''}
        {highlight && (
          <span className="rounded bg-[var(--danger-soft)] px-1 text-[9px] font-medium text-[var(--danger)]">
            强必填
          </span>
        )}
      </span>
      {isBool ? (
        <select
          value={boolToken(value) ?? value}
          disabled={readOnly}
          onChange={(e) => onChangeField(field, e.target.value)}
          className={`mt-0.5 h-7 w-full rounded border px-2 text-xs outline-none focus:border-[var(--accent-primary)] ${
            highlight
              ? 'border-[var(--danger)]/60 bg-[var(--danger-soft)]/30'
              : 'border-[var(--border-subtle)] bg-[var(--bg-canvas)]'
          } ${readOnly ? 'cursor-not-allowed opacity-70' : ''}`}
        >
          {!isColumnRequired(meta) && <option value="">（空）</option>}
          <option value="true">是</option>
          <option value="false">否</option>
          {value !== '' && boolToken(value) === null && (
            <option value={value}>{value}（非布尔值）</option>
          )}
        </select>
      ) : (
        <input
          type="text"
          value={value}
          readOnly={readOnly}
          onChange={(e) => onChangeField(field, e.target.value)}
          className={`mt-0.5 h-7 w-full rounded border px-2 text-xs outline-none focus:border-[var(--accent-primary)] ${
            highlight
              ? 'border-[var(--danger)]/60 bg-[var(--danger-soft)]/30'
              : 'border-[var(--border-subtle)] bg-[var(--bg-canvas)]'
          } ${readOnly ? 'cursor-not-allowed opacity-70' : ''}`}
        />
      )}
    </label>
  )
}

function refLabel(
  field: string,
  value: unknown,
  referenceItems: Record<string, ReferenceItem[]>,
): string {
  const code = text(value)
  const item = referenceItems[field]?.find((it) => it.value === code)
  return item ? `${item.label}（${code}）` : code
}

/** 物料门禁前置预检（前端辅助，最终以运行结果为准）。 */
function useMaterialGate(skuId: string, crossData: StudioCrossData | null) {
  return useMemo(() => {
    if (!crossData || !skuId) return null
    const isComponent = crossData.bom.some((r) => text(r.component_sku_id) === skuId)
    const isProducible = crossData.manufacturing_edges.some((r) => text(r.sku_id) === skuId)
    const hasSupply = crossData.supply_edges.some((r) => text(r.raw_sku_id) === skuId)
    return { isComponent, isProducible, hasSupply }
  }, [crossData, skuId])
}

// ---------------------------------------------------------------------------
// sites
// ---------------------------------------------------------------------------
const OPEN_HOURS_KEYS = ['receiving', 'shipping', 'production'] as const

interface HourSpan {
  key: string
  start: string
  end: string
}

function parseOpenHours(raw: string): { spans: HourSpan[]; listForm: boolean; invalid: boolean } {
  if (!raw.trim()) return { spans: [], listForm: false, invalid: false }
  try {
    const data = JSON.parse(raw) as Record<string, unknown>
    if (!data || typeof data !== 'object' || Array.isArray(data)) {
      return { spans: [], listForm: false, invalid: true }
    }
    let listForm = false
    const spans: HourSpan[] = []
    for (const [key, value] of Object.entries(data)) {
      let spanText = ''
      if (typeof value === 'string') {
        spanText = value
      } else if (Array.isArray(value)) {
        listForm = true
        spanText = text(value[0])
      } else {
        spanText = text(value)
      }
      const [start, end] = spanText.split('-')
      spans.push({ key, start: (start ?? '').trim(), end: (end ?? '').trim() })
    }
    return { spans, listForm, invalid: false }
  } catch {
    return { spans: [], listForm: false, invalid: true }
  }
}

export function SiteInspector(props: InspectorProps) {
  const { row, schemaByName, editable, onChangeField, viewMode, crossData, onJumpToTable } = props
  const [rawMode, setRawMode] = useState(false)
  if (!row) return null

  const rawJson = text(row.open_hours_json)
  const parsed = parseOpenHours(rawJson)
  const siteType = text(row.site_type)
  const siteId = text(row.site_id)

  const commitSpans = (spans: HourSpan[]) => {
    const obj: Record<string, string> = {}
    for (const span of spans) {
      if (!span.key) continue
      obj[span.key] = `${span.start}-${span.end}`
    }
    onChangeField('open_hours_json', JSON.stringify(obj))
  }

  const relatedCounts = crossData
    ? {
        lanes: crossData.transport_lanes.filter(
          (r) => text(r.origin_site_id) === siteId || text(r.dest_site_id) === siteId,
        ).length,
        policies: crossData.inventory_policies.filter((r) => text(r.facility_id) === siteId).length,
        orders: crossData.demand_orders.filter((r) => text(r.customer_id) === siteId).length,
      }
    : null

  return (
    <div className="space-y-2">
      <Section title="基础信息">
        <Field field="site_id" row={row} schemaByName={schemaByName} editable={false} onChangeField={onChangeField} />
        <Field field="site_name" row={row} schemaByName={schemaByName} editable={editable} onChangeField={onChangeField} />
        <Field field="site_type" row={row} schemaByName={schemaByName} editable={editable} onChangeField={onChangeField} />
        <Field field="timezone" row={row} schemaByName={schemaByName} editable={editable} onChangeField={onChangeField} />
        <Field field="dock_gates_count" row={row} schemaByName={schemaByName} editable={editable} onChangeField={onChangeField} />
      </Section>

      <Section title="营业时间（按作业类型起止）">
        <div className="flex items-center justify-between text-[10px] text-[var(--text-muted)]">
          <span>引擎按 `作业类型: "HH:MM-HH:MM"` 读取</span>
          <button
            type="button"
            onClick={() => setRawMode((v) => !v)}
            className="underline hover:text-[var(--text-primary)]"
          >
            {rawMode ? '可视化编辑' : '查看原始 JSON'}
          </button>
        </div>
        {parsed.invalid && (
          <div className="rounded border border-[var(--danger)]/40 bg-[var(--danger-soft)] px-2 py-1 text-[10px] text-[var(--danger)]">
            当前值不是合法 JSON 对象，保存将被服务端阻断；请修正为对象结构。
          </div>
        )}
        {parsed.listForm && (
          <div className="rounded border border-[var(--warning)]/40 bg-[var(--warning-soft)] px-2 py-1 text-[10px] text-[var(--warning)]">
            当前值为数组形式，引擎只解析单段字符串时段；保存可视化编辑后会改写为字符串时段。
          </div>
        )}
        {rawMode || parsed.invalid ? (
          <textarea
            rows={4}
            value={rawJson}
            readOnly={!editable}
            onChange={(e) => onChangeField('open_hours_json', e.target.value)}
            className="mono w-full rounded border border-[var(--border-subtle)] bg-[var(--bg-canvas)] p-2 text-[11px] outline-none focus:border-[var(--accent-primary)]"
          />
        ) : (
          <div className="space-y-1.5">
            {parsed.spans.map((span, idx) => (
              <div key={`${span.key}-${idx}`} className="flex items-center gap-1 text-[11px]">
                <select
                  value={span.key}
                  disabled={!editable}
                  onChange={(e) => {
                    const next = [...parsed.spans]
                    next[idx] = { ...span, key: e.target.value }
                    commitSpans(next)
                  }}
                  className="h-7 rounded border border-[var(--border-subtle)] bg-[var(--bg-canvas)] px-1 text-[11px]"
                >
                  {OPEN_HOURS_KEYS.map((key) => (
                    <option key={key} value={key}>
                      {key}
                    </option>
                  ))}
                  {!OPEN_HOURS_KEYS.includes(span.key as (typeof OPEN_HOURS_KEYS)[number]) && (
                    <option value={span.key}>{span.key}</option>
                  )}
                </select>
                <input
                  type="text"
                  value={span.start}
                  readOnly={!editable}
                  placeholder="08:00"
                  onChange={(e) => {
                    const next = [...parsed.spans]
                    next[idx] = { ...span, start: e.target.value }
                    commitSpans(next)
                  }}
                  className="h-7 w-20 rounded border border-[var(--border-subtle)] bg-[var(--bg-canvas)] px-1.5 text-[11px]"
                />
                <span className="text-[var(--text-muted)]">–</span>
                <input
                  type="text"
                  value={span.end}
                  readOnly={!editable}
                  placeholder="18:00"
                  onChange={(e) => {
                    const next = [...parsed.spans]
                    next[idx] = { ...span, end: e.target.value }
                    commitSpans(next)
                  }}
                  className="h-7 w-20 rounded border border-[var(--border-subtle)] bg-[var(--bg-canvas)] px-1.5 text-[11px]"
                />
                <button
                  type="button"
                  disabled={!editable}
                  onClick={() => commitSpans(parsed.spans.filter((_, i) => i !== idx))}
                  className="ml-auto rounded px-1 text-[10px] text-[var(--text-muted)] hover:text-[var(--danger)] disabled:opacity-40"
                >
                  移除
                </button>
              </div>
            ))}
            <button
              type="button"
              disabled={!editable}
              onClick={() =>
                commitSpans([...parsed.spans, { key: 'receiving', start: '08:00', end: '18:00' }])
              }
              className="rounded border border-dashed border-[var(--border-strong)] px-2 py-1 text-[11px] text-[var(--text-secondary)] hover:border-[var(--accent-primary)] disabled:opacity-40"
            >
              + 新增作业时段
            </button>
          </div>
        )}
      </Section>

      <Section title="班次日历提示">
        {siteType === 'FACTORY' ? (
          <div className="rounded border border-[var(--border-subtle)] bg-[var(--bg-surface-muted)] px-2 py-1.5 text-[11px] text-[var(--text-secondary)]">
            工厂站点：L1 车间班次窗口取 `production` 时段与产线 `daily_shift_hours`；5 天工作制（周末不排产）
            统一适用于 L1 / L2 / 网络层。
          </div>
        ) : (
          <div className="rounded border border-[var(--border-subtle)] bg-[var(--bg-surface-muted)] px-2 py-1.5 text-[11px] text-[var(--text-secondary)]">
            枢纽 / 仓库 / 客户节点：<b>不受产线 5 天班次日历约束</b>，其 `receiving` / `shipping`
            时段用于末端配送与收货窗口。
          </div>
        )}
      </Section>

      <Section title="跨表关联">
        {relatedCounts ? (
          <div className="space-y-1 text-[11px]">
            <button
              type="button"
              onClick={() => onJumpToTable('transport_lanes', siteId)}
              className="flex w-full items-center justify-between rounded px-1.5 py-1 hover:bg-[var(--bg-surface-muted)]"
            >
              <span>运输通道（起点或终点）</span>
              <span className="num text-[var(--accent-primary)]">{relatedCounts.lanes} 条 →</span>
            </button>
            <button
              type="button"
              onClick={() => onJumpToTable('inventory_policies', siteId)}
              className="flex w-full items-center justify-between rounded px-1.5 py-1 hover:bg-[var(--bg-surface-muted)]"
            >
              <span>库存策略</span>
              <span className="num text-[var(--accent-primary)]">{relatedCounts.policies} 条 →</span>
            </button>
            <button
              type="button"
              onClick={() => onJumpToTable('demand_orders', siteId)}
              className="flex w-full items-center justify-between rounded px-1.5 py-1 hover:bg-[var(--bg-surface-muted)]"
            >
              <span>客户订单</span>
              <span className="num text-[var(--accent-primary)]">{relatedCounts.orders} 条 →</span>
            </button>
          </div>
        ) : (
          <div className="text-[11px] text-[var(--text-muted)]">跨表数据未加载，暂无关联数量</div>
        )}
        {viewMode === 'engineering' && (
          <div className="mono text-[10px] text-[var(--text-muted)]">
            关联字段：transport_lanes.origin_site_id / dest_site_id、inventory_policies.facility_id、
            demand_orders.customer_id
          </div>
        )}
      </Section>
    </div>
  )
}

// ---------------------------------------------------------------------------
// transport_lanes
// ---------------------------------------------------------------------------
const RATE_FIELDS_BY_TYPE: Record<string, string[]> = {
  PER_KG_WITH_MIN: ['rate_per_kg_cny', 'min_charge_cny'],
  FIXED_PER_TRIP: ['fixed_trip_cost_cny'],
  DISTANCE_AND_FIXED: ['rate_per_km_cny', 'fixed_trip_cost_cny'],
}
const ALL_RATE_FIELDS = ['rate_per_kg_cny', 'rate_per_km_cny', 'fixed_trip_cost_cny', 'min_charge_cny']
const FTL_CAPACITY_FIELDS = ['capacity_weight_kg', 'capacity_volume_m3', 'capacity_pallets']

export function LaneInspector(props: InspectorProps) {
  const { row, schemaByName, tableMeta, editable, onChangeField, viewMode } = props
  const [trialWeight, setTrialWeight] = useState('1000')
  if (!row) return null

  const rateType = text(row.rate_type)
  const mode = text(row.transport_mode)
  const shownRateFields = RATE_FIELDS_BY_TYPE[rateType] ?? ALL_RATE_FIELDS
  const hiddenRateFields = ALL_RATE_FIELDS.filter((f) => !shownRateFields.includes(f))
  const isFtl = mode === 'FTL'

  const serverConditional = (tableMeta?.conditional_rules ?? []).filter(
    (rule) => text(row[rule.when_field]) === text(rule.when_equals),
  )

  const weight = num(trialWeight)
  const ratePerKg = num(row.rate_per_kg_cny)
  const ratePerKm = num(row.rate_per_km_cny)
  const fixedTrip = num(row.fixed_trip_cost_cny)
  const minCharge = num(row.min_charge_cny)
  const distance = num(row.distance_km)
  const capacityWeight = num(row.capacity_weight_kg)

  let trialCost: number | null = null
  if (rateType === 'PER_KG_WITH_MIN' && weight !== null && ratePerKg !== null) {
    trialCost = Math.max(weight * ratePerKg, minCharge ?? 0)
  } else if (rateType === 'FIXED_PER_TRIP' && fixedTrip !== null) {
    trialCost = fixedTrip
  } else if (rateType === 'DISTANCE_AND_FIXED' && distance !== null && ratePerKm !== null) {
    trialCost = distance * ratePerKm + (fixedTrip ?? 0)
  }
  const overloaded = weight !== null && capacityWeight !== null && weight > capacityWeight

  return (
    <div className="space-y-2">
      <Section title="基础信息">
        <Field field="lane_id" row={row} schemaByName={schemaByName} editable={false} onChangeField={onChangeField} />
        <div className="grid grid-cols-2 gap-1.5">
          <Field field="origin_site_id" row={row} schemaByName={schemaByName} editable={editable} onChangeField={onChangeField} />
          <Field field="dest_site_id" row={row} schemaByName={schemaByName} editable={editable} onChangeField={onChangeField} />
        </div>
        <div className="text-[10px] text-[var(--text-muted)]">
          起点：{refLabel('origin_site_id', row.origin_site_id, props.referenceItems)}｜终点：
          {refLabel('dest_site_id', row.dest_site_id, props.referenceItems)}
        </div>
        <div className="grid grid-cols-2 gap-1.5">
          <Field field="transport_mode" row={row} schemaByName={schemaByName} editable={editable} onChangeField={onChangeField} />
          <Field field="vehicle_type" row={row} schemaByName={schemaByName} editable={editable} onChangeField={onChangeField} />
        </div>
      </Section>

      <Section title={`计费方式：${rateType || '未设置'}`}>
        <Field field="rate_type" row={row} schemaByName={schemaByName} editable={editable} onChangeField={onChangeField} />
        {shownRateFields.map((field) => (
          <Field
            key={field}
            field={field}
            row={row}
            schemaByName={schemaByName}
            editable={editable}
            onChangeField={onChangeField}
          />
        ))}
        {hiddenRateFields.length > 0 && (
          <div className="text-[10px] text-[var(--text-muted)]">
            已隐藏与当前计费方式无关的费率字段（
            {hiddenRateFields.map((f) => labelOf(f, schemaByName, viewMode)).join('、')}
            ）；网格切到「全部字段」可查看。
          </div>
        )}
      </Section>

      <Section title={isFtl ? '容量上限（FTL 三项强必填）' : '容量上限'}>
        {FTL_CAPACITY_FIELDS.map((field) => (
          <Field
            key={field}
            field={field}
            row={row}
            schemaByName={schemaByName}
            editable={editable}
            onChangeField={onChangeField}
            highlight={isFtl}
          />
        ))}
        {serverConditional.length > 0 && (
          <div className="text-[10px] text-[var(--text-muted)]">
            服务端条件规则：
            {serverConditional
              .map((rule) =>
                viewMode === 'engineering'
                  ? `${rule.when_field}=${text(rule.when_equals)} → ${rule.then_field}（${rule.code}）`
                  : `${labelOf(rule.when_field, schemaByName, viewMode)} = ${text(rule.when_equals)} → ${labelOf(rule.then_field, schemaByName, viewMode)}`,
              )
              .join('；')}
          </div>
        )}
        <div className="text-[10px] text-[var(--text-muted)]">
          最终裁决在服务端统一校验；前端高亮仅为录入辅助。
        </div>
      </Section>

      <Section title="单票运费试算">
        <label className="block text-[11px]">
          <span className="text-[var(--text-muted)]">试算重量（kg）</span>
          <input
            type="text"
            value={trialWeight}
            onChange={(e) => setTrialWeight(e.target.value)}
            className="num mt-0.5 h-7 w-full rounded border border-[var(--border-subtle)] bg-[var(--bg-canvas)] px-2 text-xs outline-none focus:border-[var(--accent-primary)]"
          />
        </label>
        <div className="rounded border border-[var(--border-subtle)] bg-[var(--bg-surface-muted)] px-2 py-1.5 text-[11px]">
          {trialCost === null ? (
            <span className="text-[var(--text-muted)]">当前计费方式或费率字段不完整，无法试算</span>
          ) : (
            <span>
              估算运费：<b className="num">{trialCost.toFixed(2)}</b> CNY
              <span className="ml-1 text-[10px] text-[var(--text-muted)]">（前端估算，最终以引擎核算为准）</span>
            </span>
          )}
          {overloaded && (
            <div className="mt-1 text-[10px] text-[var(--danger)]">
              试算重量已超过载重上限 {capacityWeight} kg
            </div>
          )}
        </div>
        {viewMode === 'engineering' && (
          <div className="mono text-[10px] text-[var(--text-muted)]">
            口径：PER_KG_WITH_MIN=max(重量×rate_per_kg_cny, min_charge_cny)；FIXED_PER_TRIP=fixed_trip_cost_cny；
            DISTANCE_AND_FIXED=distance_km×rate_per_km_cny+fixed_trip_cost_cny
          </div>
        )}
      </Section>

      <Section title="时效">
        <div className="grid grid-cols-2 gap-1.5">
          <Field field="distance_km" row={row} schemaByName={schemaByName} editable={editable} onChangeField={onChangeField} />
          <Field field="transit_hours" row={row} schemaByName={schemaByName} editable={editable} onChangeField={onChangeField} />
        </div>
        <Field field="cutoff_time_hhmm" row={row} schemaByName={schemaByName} editable={editable} onChangeField={onChangeField} />
      </Section>
    </div>
  )
}

// ---------------------------------------------------------------------------
// inventory_policies / bom
// ---------------------------------------------------------------------------
export function InventoryInspector(props: InspectorProps) {
  const { row, schemaByName, tableMeta, editable, onChangeField, crossData, viewMode } = props
  if (!row) return null
  const skuId = text(row.sku_id)
  const gate = useMaterialGate(skuId, crossData)
  const s = num(row.safety_stock_s)
  const S = num(row.target_max_S)
  const onHand = num(row.initial_on_hand)
  const crossRules = tableMeta?.cross_field_rules ?? []
  const sSOk = s === null || S === null ? null : S >= s

  return (
    <div className="space-y-2">
      <Section title="基础信息">
        <Field field="facility_id" row={row} schemaByName={schemaByName} editable={editable} onChangeField={onChangeField} />
        <Field field="sku_id" row={row} schemaByName={schemaByName} editable={editable} onChangeField={onChangeField} />
        <div className="text-[10px] text-[var(--text-muted)]">
          设施：{refLabel('facility_id', row.facility_id, props.referenceItems)}｜物料：
          {refLabel('sku_id', row.sku_id, props.referenceItems)}
        </div>
      </Section>

      <Section title="(s, S) 补货策略">
        <div className="grid grid-cols-3 gap-1.5">
          <Field field="initial_on_hand" row={row} schemaByName={schemaByName} editable={editable} onChangeField={onChangeField} />
          <Field field="safety_stock_s" row={row} schemaByName={schemaByName} editable={editable} onChangeField={onChangeField} />
          <Field field="target_max_S" row={row} schemaByName={schemaByName} editable={editable} onChangeField={onChangeField} />
        </div>
        {crossRules.length > 0 && (
          <div className="text-[10px] text-[var(--text-muted)]">
            服务端跨字段规则：
            {crossRules
              .map((rule) =>
                viewMode === 'engineering'
                  ? `${rule.left} ≥ ${rule.right}（${rule.code}）`
                  : `${labelOf(rule.left, schemaByName, viewMode)} ≥ ${labelOf(rule.right, schemaByName, viewMode)}`,
              )
              .join('；')}
          </div>
        )}
        {sSOk === false && (
          <div className="rounded border border-[var(--danger)]/40 bg-[var(--danger-soft)] px-2 py-1 text-[10px] text-[var(--danger)]">
            当前 S（{S}）小于 s（{s}），保存将被服务端阻断。
          </div>
        )}
        <div className="grid grid-cols-2 gap-1.5">
          <Field field="annual_holding_rate" row={row} schemaByName={schemaByName} editable={editable} onChangeField={onChangeField} />
          <Field field="stockout_penalty_cny_per_unit" row={row} schemaByName={schemaByName} editable={editable} onChangeField={onChangeField} />
        </div>
        <div className="text-[10px] text-[var(--text-muted)]">
          年持货费率与缺货损失单价共同决定补货权衡；策略库模板与三级继承属 Slice C 范围。
        </div>
      </Section>

      <Section title="物料门禁前置预检">
        {!gate ? (
          <div className="text-[11px] text-[var(--text-muted)]">
            跨表数据未加载，未做前端预检（最终以运行结果为准）。
          </div>
        ) : (
          <div className="space-y-1.5 text-[11px]">
            {gate.isComponent && gate.isProducible && (onHand ?? 0) <= 0 && (
              <div className="rounded border border-[var(--danger)]/40 bg-[var(--danger-soft)] px-2 py-1.5 text-[var(--danger)]">
                该物料是多级工艺中的<b>自产半成品</b>且期初库存为 0：L1 / L2 默认强制校验半成品库存与供给批，
                缺料将<b>硬阻断开工</b>。
              </div>
            )}
            {gate.isComponent && !gate.isProducible && !gate.hasSupply && (onHand ?? 0) <= 0 && (
              <div className="rounded border border-[var(--warning)]/40 bg-[var(--warning-soft)] px-2 py-1.5 text-[var(--warning)]">
                该物料是<b>无供给信息的外购原料</b>（无供应边且无期初库存）：运行结果将触发
                <b> kpi_publishable=False</b>，KPI 不可发布。
              </div>
            )}
            {gate.isComponent && gate.isProducible && (onHand ?? 0) > 0 && (
              <div className="text-[var(--text-secondary)]">
                自产半成品，期初库存 {onHand} 件；L1 / L2 会校验半成品库存与供给批。
              </div>
            )}
            {gate.isComponent && !gate.isProducible && gate.hasSupply && (onHand ?? 0) > 0 && (
              <div className="text-[var(--text-secondary)]">
                外购原料，供应渠道与期初库存齐备（期初 {onHand} 件）；未触发门禁预检。
              </div>
            )}
            {gate.isComponent && !gate.isProducible && !gate.hasSupply && (onHand ?? 0) > 0 && (
              <div className="text-[var(--text-secondary)]">
                该原料<b>无供应商供货渠道</b>，但期初库存 {onHand} 件；本轮未触发 kpi_publishable 门禁。
              </div>
            )}
            {!gate.isComponent && (
              <div className="text-[var(--text-muted)]">
                该物料未作为 BOM 组件出现，未触发半成品 / 无供给原料门禁预检。
              </div>
            )}
            <div className="text-[10px] text-[var(--text-muted)]">
              前端辅助预检，最终以运行结果与 kpi_publishable 为准。
            </div>
          </div>
        )}
        {viewMode === 'engineering' && (
          <div className="mono text-[10px] text-[var(--text-muted)]">
            预检来源：bom.component_sku_id、manufacturing_edges.sku_id、supply_edges.raw_sku_id
          </div>
        )}
      </Section>
    </div>
  )
}

export function BomInspector(props: InspectorProps) {
  const { row, schemaByName, editable, onChangeField, crossData } = props
  if (!row) return null
  const finished = text(row.finished_sku_id)
  const component = text(row.component_sku_id)
  const selfLoop = finished !== '' && finished === component
  const producible = crossData
    ? crossData.manufacturing_edges.some((r) => text(r.sku_id) === component)
    : null

  return (
    <div className="space-y-2">
      <Section title="BOM 明细">
        <Field field="finished_sku_id" row={row} schemaByName={schemaByName} editable={editable} onChangeField={onChangeField} />
        <Field field="component_sku_id" row={row} schemaByName={schemaByName} editable={editable} onChangeField={onChangeField} />
        <Field field="component_qty" row={row} schemaByName={schemaByName} editable={editable} onChangeField={onChangeField} />
        <div className="text-[10px] text-[var(--text-muted)]">
          成品：{refLabel('finished_sku_id', row.finished_sku_id, props.referenceItems)}｜组件：
          {refLabel('component_sku_id', row.component_sku_id, props.referenceItems)}
        </div>
      </Section>
      <Section title="多级工艺与门禁提示">
        {selfLoop && (
          <div className="rounded border border-[var(--danger)]/40 bg-[var(--danger-soft)] px-2 py-1 text-[10px] text-[var(--danger)]">
            成品与组件相同（自循环），请修正。
          </div>
        )}
        {producible === null ? (
          <div className="text-[11px] text-[var(--text-muted)]">跨表数据未加载，未标注自产半成品。</div>
        ) : producible ? (
          <div className="rounded border border-[var(--warning)]/40 bg-[var(--warning-soft)] px-2 py-1.5 text-[11px] text-[var(--warning)]">
            组件 <b>{component}</b> 为多级工艺中的<b>自产半成品</b>：L1 / L2 默认强制校验其库存与供给批，
            缺料将硬阻断开工。
          </div>
        ) : (
          <div className="text-[11px] text-[var(--text-secondary)]">
            组件 <b>{component}</b> 为外购原料；若既无供应边也无期初库存，运行将触发 kpi_publishable=False。
          </div>
        )}
      </Section>
    </div>
  )
}

// ---------------------------------------------------------------------------
// products / demand_orders / production_lines
// ---------------------------------------------------------------------------
export function ProductInspector(props: InspectorProps) {
  const { row, schemaByName, editable, onChangeField } = props
  if (!row) return null
  const unitWeight = num(row.unit_weight_kg)
  const unitVolume = num(row.unit_volume_m3)
  const perPallet = num(row.units_per_pallet)
  const palletWeight = unitWeight !== null && perPallet !== null ? unitWeight * perPallet : null
  const palletVolume = unitVolume !== null && perPallet !== null ? unitVolume * perPallet : null

  return (
    <div className="space-y-2">
      <Section title="基础属性">
        <Field field="sku_id" row={row} schemaByName={schemaByName} editable={false} onChangeField={onChangeField} />
        <Field field="sku_name" row={row} schemaByName={schemaByName} editable={editable} onChangeField={onChangeField} />
        <div className="grid grid-cols-2 gap-1.5">
          <Field field="product_family" row={row} schemaByName={schemaByName} editable={editable} onChangeField={onChangeField} />
          <Field field="base_unit" row={row} schemaByName={schemaByName} editable={editable} onChangeField={onChangeField} />
        </div>
      </Section>
      <Section title="包装计量与每托盘换算">
        <div className="grid grid-cols-3 gap-1.5">
          <Field field="unit_weight_kg" row={row} schemaByName={schemaByName} editable={editable} onChangeField={onChangeField} />
          <Field field="unit_volume_m3" row={row} schemaByName={schemaByName} editable={editable} onChangeField={onChangeField} />
          <Field field="units_per_pallet" row={row} schemaByName={schemaByName} editable={editable} onChangeField={onChangeField} />
        </div>
        <div className="rounded border border-[var(--border-subtle)] bg-[var(--bg-surface-muted)] px-2 py-1.5 text-[11px]">
          {palletWeight === null || palletVolume === null ? (
            <span className="text-[var(--text-muted)]">单件重量 / 体积 / 每托盘件数不完整，无法换算</span>
          ) : (
            <span>
              每托盘毛重 <b className="num">{palletWeight.toFixed(2)}</b> kg｜体积{' '}
              <b className="num">{palletVolume.toFixed(3)}</b> m³
            </span>
          )}
        </div>
        <Field field="unit_value" row={row} schemaByName={schemaByName} editable={editable} onChangeField={onChangeField} />
      </Section>
    </div>
  )
}

export function OrderInspector(props: InspectorProps) {
  const { row, schemaByName, tableMeta, editable, onChangeField, viewMode } = props
  if (!row) return null
  const created = text(row.order_created_at)
  const due = text(row.customer_due_at)
  const crossRules = tableMeta?.cross_field_rules ?? []
  const dueOk = created && due ? due >= created : null

  return (
    <div className="space-y-2">
      <Section title="订单事件">
        <Field field="trace_id" row={row} schemaByName={schemaByName} editable={false} onChangeField={onChangeField} />
        <Field field="customer_id" row={row} schemaByName={schemaByName} editable={editable} onChangeField={onChangeField} />
        <Field field="sku_id" row={row} schemaByName={schemaByName} editable={editable} onChangeField={onChangeField} />
        <div className="text-[10px] text-[var(--text-muted)]">
          客户：{refLabel('customer_id', row.customer_id, props.referenceItems)}｜物料：
          {refLabel('sku_id', row.sku_id, props.referenceItems)}
        </div>
        <Field field="order_qty" row={row} schemaByName={schemaByName} editable={editable} onChangeField={onChangeField} />
        <div className="grid grid-cols-2 gap-1.5">
          <Field field="order_created_at" row={row} schemaByName={schemaByName} editable={editable} onChangeField={onChangeField} />
          <Field field="customer_due_at" row={row} schemaByName={schemaByName} editable={editable} onChangeField={onChangeField} />
        </div>
      </Section>
      <Section title="交期校核">
        {crossRules.length > 0 && (
          <div className="text-[10px] text-[var(--text-muted)]">
            服务端跨字段规则：
            {crossRules
              .map((rule) =>
                viewMode === 'engineering'
                  ? `${rule.left} ≥ ${rule.right}（${rule.code}）`
                  : `${labelOf(rule.left, schemaByName, viewMode)} ≥ ${labelOf(rule.right, schemaByName, viewMode)}`,
              )
              .join('；')}
          </div>
        )}
        {dueOk === false && (
          <div className="rounded border border-[var(--danger)]/40 bg-[var(--danger-soft)] px-2 py-1 text-[10px] text-[var(--danger)]">
            期望交期早于下单时间，保存将被服务端阻断。
          </div>
        )}
        <div className="text-[10px] text-[var(--text-muted)]">
          本页为客户订单事件；与 ALX 周期分布规则的区别属二批规划，18 月滚动预测为只读 / 规划页签。
        </div>
      </Section>
    </div>
  )
}

export function LineShiftInspector(props: InspectorProps) {
  const { row, schemaByName, editable, onChangeField, workdaysPerWeek, viewMode, onJumpToTable } =
    props
  if (!row) return null
  const dailyHours = num(row.daily_shift_hours)
  const rate = num(row.rate_units_per_hour)
  const weeklyHours = dailyHours === null ? null : dailyHours * workdaysPerWeek
  const weeklyUnits = weeklyHours !== null && rate !== null ? weeklyHours * rate : null

  return (
    <div className="space-y-2">
      <Section title="产线资源">
        <Field field="line_id" row={row} schemaByName={schemaByName} editable={false} onChangeField={onChangeField} />
        <Field field="line_name" row={row} schemaByName={schemaByName} editable={editable} onChangeField={onChangeField} />
        <Field field="factory_id" row={row} schemaByName={schemaByName} editable={editable} onChangeField={onChangeField} />
        <Field field="supported_families" row={row} schemaByName={schemaByName} editable={editable} onChangeField={onChangeField} />
      </Section>
      <Section title={`周名义产能换算（${workdaysPerWeek} 天工作制）`}>
        <div className="grid grid-cols-2 gap-1.5">
          <Field field="daily_shift_hours" row={row} schemaByName={schemaByName} editable={editable} onChangeField={onChangeField} />
          <Field field="rate_units_per_hour" row={row} schemaByName={schemaByName} editable={editable} onChangeField={onChangeField} />
        </div>
        <div className="rounded border border-[var(--border-subtle)] bg-[var(--bg-surface-muted)] px-2 py-1.5 text-[11px]">
          {weeklyHours === null ? (
            <span className="text-[var(--text-muted)]">日班工时缺失，无法换算</span>
          ) : (
            <span>
              日班工时 <b className="num">{dailyHours}</b> h × <b className="num">{workdaysPerWeek}</b> 天 = 周名义{' '}
              <b className="num">{weeklyHours.toFixed(1)}</b> h
              {weeklyUnits !== null && (
                <>
                  ｜周名义产量 <b className="num">{weeklyUnits.toFixed(0)}</b> 件
                </>
              )}
            </span>
          )}
        </div>
        <div className="text-[10px] text-[var(--text-muted)]">
          周末不排产；L1 车间、ALX 结果解析与厂际网络求解共用同一工作制口径。
        </div>
      </Section>
      <Section title="班次阶梯与有效产能">
        <div className="rounded border border-[var(--border-subtle)] bg-[var(--bg-surface-muted)] px-2 py-1.5 text-[11px] text-[var(--text-secondary)]">
          <span>{CAPABILITY_META.registry.dot}</span> 产线班次阶梯
          {viewMode === 'engineering' ? '（production_shift_tiers）' : ''}
          <b>已入库 · 可按期间编辑</b>：班次、工时、有效产能系数与委外契约在独立库表中按「产线 + 期间」维护。
          <div className="mt-1.5">
            <button
              type="button"
              onClick={() => onJumpToTable('production_shift_tiers', text(row.line_id))}
              className="rounded border border-[var(--accent-primary)] px-2 py-0.5 text-[10px] font-medium text-[var(--accent-primary)] hover:bg-[var(--accent-primary-soft)]"
            >
              打开该产线的班次阶梯
            </button>
          </div>
          {viewMode === 'engineering' && (
            <div className="mt-1 text-[10px] text-[var(--text-muted)]">
              字段与规则以 engine/schema_registry.py::PRODUCTION_SHIFT_TIERS 为准；该表无案例 CSV 映射，保存只写工程库。
            </div>
          )}
        </div>
      </Section>
      <Section title="加工成本">
        <Field field="processing_cost_cny_per_unit" row={row} schemaByName={schemaByName} editable={editable} onChangeField={onChangeField} />
      </Section>
    </div>
  )
}

// ---------------------------------------------------------------------------
// production_shift_tiers（Q8-A 独立库表：产线 × 期间）
// ---------------------------------------------------------------------------
export function ShiftTierInspector(props: InspectorProps) {
  const {
    row,
    schemaByName,
    tableMeta,
    referenceItems,
    editable,
    onChangeField,
    viewMode,
    workdaysPerWeek,
    onJumpToTable,
  } = props
  if (!row) return null

  const lineId = text(row.line_id)
  const periodId = text(row.period_id)
  const baseShifts = num(row.base_shifts)
  const maxShifts = num(row.max_shifts)
  const hoursPerShift = num(row.hours_per_shift_month)
  const ratio = num(row.calibrated_effective_cap_ratio)
  const overtimeHours = num(row.max_overtime_hours_per_month)
  const overtimeCost = num(row.overtime_cost_cny_per_hour)
  const subcontractAllowed = boolToken(row.subcontract_allowed)
  const subcontractMax = num(row.subcontract_max_units_per_month)

  const baseHours =
    baseShifts !== null && hoursPerShift !== null ? baseShifts * hoursPerShift : null
  const maxHours = maxShifts !== null && hoursPerShift !== null ? maxShifts * hoursPerShift : null
  const effectiveHours = baseHours !== null && ratio !== null ? baseHours * ratio : null
  const extraShifts = baseShifts !== null && maxShifts !== null ? maxShifts - baseShifts : null
  const overtimeCapCost =
    overtimeHours !== null && overtimeCost !== null ? overtimeHours * overtimeCost : null
  const shiftsOk = baseShifts === null || maxShifts === null || maxShifts >= baseShifts

  const crossRules = tableMeta?.cross_field_rules ?? []
  const desc = (field: string): string => schemaByName.get(field)?.description ?? ''
  const isEmpty = (field: string): boolean => {
    const v = row[field]
    return v === null || v === undefined || String(v) === ''
  }
  const defaultText = (field: string): string => {
    const meta = schemaByName.get(field)
    if (!meta?.has_default) return ''
    if (meta.dtype === 'bool') return boolToken(meta.default) === 'true' ? '是' : '否'
    return String(meta.default ?? '')
  }
  const emptyWithDefaults = Object.keys(row).filter(
    (field) => schemaByName.get(field)?.has_default && isEmpty(field),
  )

  return (
    <div className="space-y-2">
      {emptyWithDefaults.length > 0 && (
        <div className="rounded border border-[var(--border-subtle)] bg-[var(--bg-surface-muted)] px-2 py-1 text-[10px] text-[var(--text-muted)]">
          留空字段将按规范字段模型回填默认值：
          {emptyWithDefaults
            .map((field) => `${labelOf(field, schemaByName, viewMode)}=${defaultText(field)}`)
            .join('、')}
        </div>
      )}

      <Section title="产线与期间">
        <Field
          field="line_id"
          row={row}
          schemaByName={schemaByName}
          editable={editable}
          onChangeField={onChangeField}
        />
        <div className="text-[10px] text-[var(--text-muted)]">
          产线：{refLabel('line_id', row.line_id, referenceItems) || '未选择'}
        </div>
        <Field
          field="period_id"
          row={row}
          schemaByName={schemaByName}
          editable={editable}
          onChangeField={onChangeField}
        />
        <div className="text-[10px] text-[var(--text-muted)]">
          {periodId === '' || periodId === 'DEFAULT'
            ? '当前为产线默认行：某期间没有专属行时回退到本行。'
            : `当前为期间专属行（${periodId}）：仅该期间使用本行参数。`}
        </div>
        <div className="flex flex-wrap gap-1.5">
          <button
            type="button"
            onClick={() => onJumpToTable('production_lines', lineId)}
            className="rounded border border-[var(--border-subtle)] px-2 py-0.5 text-[10px] text-[var(--text-secondary)] hover:bg-[var(--bg-surface-muted)]"
          >
            查看产线资源
          </button>
        </div>
      </Section>

      <Section title={`班次与月度名义产能（${workdaysPerWeek} 天工作制）`}>
        <div className="grid grid-cols-2 gap-1.5">
          <Field
            field="base_shifts"
            row={row}
            schemaByName={schemaByName}
            editable={editable}
            onChangeField={onChangeField}
          />
          <Field
            field="max_shifts"
            row={row}
            schemaByName={schemaByName}
            editable={editable}
            onChangeField={onChangeField}
          />
        </div>
        <Field
          field="hours_per_shift_month"
          row={row}
          schemaByName={schemaByName}
          editable={editable}
          onChangeField={onChangeField}
        />
        <div className="rounded border border-[var(--border-subtle)] bg-[var(--bg-surface-muted)] px-2 py-1.5 text-[11px]">
          {baseHours === null ? (
            <span className="text-[var(--text-muted)]">班次数或每班月工时缺失，无法换算</span>
          ) : (
            <div className="space-y-0.5">
              <div>
                基础班次月名义工时：<b className="num">{baseShifts}</b> 班 ×{' '}
                <b className="num">{hoursPerShift}</b> h = <b className="num">{baseHours.toFixed(1)}</b> h
              </div>
              {maxHours !== null && extraShifts !== null && (
                <div>
                  最大班次月名义工时：<b className="num">{maxShifts}</b> 班 ×{' '}
                  <b className="num">{hoursPerShift}</b> h = <b className="num">{maxHours.toFixed(1)}</b> h
                  （可加开 <b className="num">{extraShifts}</b> 班）
                </div>
              )}
              {effectiveHours !== null && (
                <div>
                  基础班次有效产能工时：<b className="num">{baseHours.toFixed(1)}</b> h × 系数{' '}
                  <b className="num">{ratio}</b> = <b className="num">{effectiveHours.toFixed(1)}</b> h
                </div>
              )}
            </div>
          )}
        </div>
        <div className="text-[10px] text-[var(--text-muted)]">
          本表按月登记班次与工时；{workdaysPerWeek} 天工作制下周末不排产。
        </div>
        {crossRules.length > 0 && (
          <div className="text-[10px] text-[var(--text-muted)]">
            服务端跨字段规则：
            {crossRules
              .map((rule) =>
                viewMode === 'engineering'
                  ? `${rule.left} ≥ ${rule.right}（${rule.code}）`
                  : `${labelOf(rule.left, schemaByName, viewMode)} ≥ ${labelOf(rule.right, schemaByName, viewMode)}`,
              )
              .join('；')}
          </div>
        )}
        {shiftsOk === false && (
          <div className="rounded border border-[var(--danger)]/40 bg-[var(--danger-soft)] px-2 py-1 text-[10px] text-[var(--danger)]">
            最大班次数小于基础班次数，保存将被服务端阻断。
          </div>
        )}
      </Section>

      <Section title="有效产能系数与标定来源">
        <Field
          field="calibrated_effective_cap_ratio"
          row={row}
          schemaByName={schemaByName}
          editable={editable}
          onChangeField={onChangeField}
        />
        <Field
          field="calibration_source"
          row={row}
          schemaByName={schemaByName}
          editable={editable}
          onChangeField={onChangeField}
        />
        {desc('calibration_source') && (
          <div className="text-[10px] text-[var(--text-muted)]">{desc('calibration_source')}</div>
        )}
        <div className="grid grid-cols-2 gap-1.5">
          <Field
            field="representative_weeks"
            row={row}
            schemaByName={schemaByName}
            editable={editable}
            onChangeField={onChangeField}
          />
          <Field
            field="season_code"
            row={row}
            schemaByName={schemaByName}
            editable={editable}
            onChangeField={onChangeField}
          />
        </div>
        {desc('season_code') && (
          <div className="text-[10px] text-[var(--text-muted)]">{desc('season_code')}</div>
        )}
      </Section>

      <Section title="加开班次与加班">
        <Field
          field="extra_shift_fixed_cost_cny_per_month"
          row={row}
          schemaByName={schemaByName}
          editable={editable}
          onChangeField={onChangeField}
        />
        <div className="grid grid-cols-2 gap-1.5">
          <Field
            field="max_overtime_hours_per_month"
            row={row}
            schemaByName={schemaByName}
            editable={editable}
            onChangeField={onChangeField}
          />
          <Field
            field="overtime_cost_cny_per_hour"
            row={row}
            schemaByName={schemaByName}
            editable={editable}
            onChangeField={onChangeField}
          />
        </div>
        {overtimeCapCost !== null && (
          <div className="text-[10px] text-[var(--text-muted)]">
            试算：月最大加班工时 × 加班小时成本 = <b className="num">{overtimeCapCost.toFixed(0)}</b>{' '}
            CNY/月（上限口径，非实际发生额）。
          </div>
        )}
      </Section>

      <Section title="委外补产能">
        <Field
          field="subcontract_allowed"
          row={row}
          schemaByName={schemaByName}
          editable={editable}
          onChangeField={onChangeField}
        />
        <div className="grid grid-cols-2 gap-1.5">
          <Field
            field="subcontract_max_units_per_month"
            row={row}
            schemaByName={schemaByName}
            editable={editable}
            onChangeField={onChangeField}
          />
          <Field
            field="subcontract_premium_cny_per_unit"
            row={row}
            schemaByName={schemaByName}
            editable={editable}
            onChangeField={onChangeField}
          />
        </div>
        {subcontractAllowed === 'false' && (
          <div className="text-[10px] text-[var(--text-muted)]">
            当前行不允许委外：委外上限与单件溢价仅在允许委外时才有意义。
          </div>
        )}
        {subcontractAllowed !== 'false' && subcontractMax === 0 && (
          <div className="text-[10px] text-[var(--text-muted)]">
            月委外上限为 0：即使允许委外，本行可提供的委外补产能为 0。
          </div>
        )}
      </Section>
    </div>
  )
}

// ---------------------------------------------------------------------------
// 通用行详情（含 events 随 occurrence_type 动态显隐）
// ---------------------------------------------------------------------------
const EVENT_FIELD_GROUPS: Record<string, string[]> = {
  Date: ['occurrence_at', 'end_at'],
  Delay: ['delay_days'],
  Random: ['probability'],
}

export function GenericRowInspector(props: InspectorProps) {
  const { tableName, row, schemaByName, editable, onChangeField, viewMode } = props
  if (!row) return null
  const occurrence = tableName === 'events' ? text(row.occurrence_type) : ''
  const eventFields = EVENT_FIELD_GROUPS[occurrence] ?? []

  const fields = Object.keys(row).filter((field) => {
    if (tableName !== 'events') return true
    const dynamic = Object.values(EVENT_FIELD_GROUPS).flat()
    if (!dynamic.includes(field)) return true
    return eventFields.includes(field)
  })

  return (
    <div className="space-y-2">
      <Section title={viewMode === 'business' ? '字段明细' : '字段明细（工程视角）'}>
        {fields.map((field) => (
          <Field
            key={field}
            field={field}
            row={row}
            schemaByName={schemaByName}
            editable={editable}
            onChangeField={onChangeField}
          />
        ))}
      </Section>
      {tableName === 'events' && (
        <div className="text-[10px] text-[var(--text-muted)]">
          随{labelOf('occurrence_type', schemaByName, viewMode)} = {occurrence || '未设置'} 显示：
          {eventFields.map((f) => labelOf(f, schemaByName, viewMode)).join('、') || '无动态字段'}
        </div>
      )}
    </div>
  )
}
