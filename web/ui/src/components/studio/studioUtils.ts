import type { TableColumnSchema, ValidationIssue } from '../../api/types'

/** 字段是否必填：规范字段模型优先，未纳入首期的表回退到 ORM 推导的 nullable。 */
export function isColumnRequired(col: TableColumnSchema | undefined): boolean {
  if (!col) return true
  if (typeof col.required === 'boolean') return col.required
  return !col.nullable
}

/**
 * 布尔字段（规范字段模型 `dtype="bool"`）识别：服务端接受 bool / 0·1 / "true"·"false"（大小写不敏感）。
 * 前端只用于展示与下拉取值，不改写单元格原值；无法识别时返回 null，由调用方保留原值展示。
 */
export function boolToken(value: unknown): 'true' | 'false' | null {
  if (value === null || value === undefined || value === '') return null
  const raw = String(value).trim().toLowerCase()
  if (raw === 'true' || raw === '1') return 'true'
  if (raw === 'false' || raw === '0') return 'false'
  return null
}

/** 把单条结构化问题渲染为一行可读文本。 */
export function formatIssue(issue: ValidationIssue): string {
  const loc = [issue.table, issue.row_id, issue.field].filter(Boolean).join(' ')
  const rowNo = issue.row_index === null ? '' : `（第 ${issue.row_index + 1} 行）`
  return `[${issue.code}] ${loc}${rowNo}：${issue.message}`
}

/** 按列定义生成一行空白草稿。 */
export function blankRow(
  columns: string[],
  schema: TableColumnSchema[],
): Record<string, unknown> {
  const schemaByName = new Map(schema.map((s) => [s.name, s]))
  const row: Record<string, unknown> = {}
  for (const col of columns) {
    const s = schemaByName.get(col)
    row[col] = s && s.type !== 'string' && !s.nullable ? 0 : s?.nullable ? null : ''
  }
  return row
}

/** 解析 Excel/CSV 粘贴文本（支持 Tab / 逗号分隔，可带表头）。 */
export function parseSpreadsheetPaste(
  rawText: string,
  columns: string[],
  schema: TableColumnSchema[],
): Array<Record<string, unknown>> {
  const lines = rawText
    .replace(/\r\n/g, '\n')
    .replace(/\r/g, '\n')
    .split('\n')
    .filter((ln) => ln.trim().length > 0)
  if (lines.length === 0 || columns.length === 0) return []

  const delim = lines[0].includes('\t') ? '\t' : ','
  const splitLine = (ln: string) => ln.split(delim).map((cell) => cell.trim())
  const firstCells = splitLine(lines[0])
  const colSet = new Set(columns)
  const matchedHeaders = firstCells.filter((c) => colSet.has(c)).length
  const hasHeader = matchedHeaders >= Math.min(2, columns.length)
  const mappedCols = hasHeader ? firstCells : columns
  const dataLines = hasHeader ? lines.slice(1) : lines
  const schemaByName = new Map(schema.map((s) => [s.name, s]))

  return dataLines.map((ln) => {
    const cells = splitLine(ln)
    const row: Record<string, unknown> = {}
    for (const c of columns) {
      const s = schemaByName.get(c)
      row[c] = s && s.type !== 'string' && !s.nullable ? 0 : s?.nullable ? null : ''
    }
    mappedCols.forEach((colName, i) => {
      if (!colSet.has(colName) || i >= cells.length) return
      const raw = cells[i]
      const s = schemaByName.get(colName)
      if (raw === '') {
        row[colName] = s?.nullable ? null : ''
      } else {
        row[colName] = raw
      }
    })
    return row
  })
}

/** 解析单元格级粘贴的 TSV 块（保留空单元格），返回二维字符串数组。 */
export function parseTsvBlock(text: string): string[][] {
  return text
    .replace(/\r\n/g, '\n')
    .replace(/\r/g, '\n')
    .split('\n')
    .filter((ln, idx, arr) => !(idx === arr.length - 1 && ln === ''))
    .map((ln) => ln.split('\t'))
}

/** 判断粘贴内容是否为多单元格块（需按块写入而非单格覆盖）。 */
export function isBlockPaste(text: string): boolean {
  return text.includes('\t') || text.includes('\n')
}
