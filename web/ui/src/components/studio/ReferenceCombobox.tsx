import { useEffect, useMemo, useState } from 'react'
import type { ReferenceItem } from '../../api/types'

interface ReferenceComboboxProps {
  value: string
  items: ReferenceItem[]
  disabled?: boolean
  viewMode: 'business' | 'engineering'
  borderClassName?: string
  title?: string
  onChange: (next: string) => void
}

/**
 * 可搜索外键选择器：替换原生 `<datalist>`。
 * - 支持按中文业务名或编码模糊检索；
 * - 选项展示 `业务名 · 编码 [角色]`，选中后写回规范编码；
 * - 允许直接输入候选外的编码（最终由服务端统一校验裁决）。
 */
export function ReferenceCombobox({
  value,
  items,
  disabled,
  viewMode,
  borderClassName,
  title,
  onChange,
}: ReferenceComboboxProps) {
  const [open, setOpen] = useState(false)
  const [query, setQuery] = useState('')
  const [touched, setTouched] = useState(false)
  const [activeIndex, setActiveIndex] = useState(0)

  const matched = useMemo(() => {
    const q = query.trim().toLowerCase()
    if (!q) return items
    return items.filter(
      (item) =>
        item.value.toLowerCase().includes(q) || item.label.toLowerCase().includes(q),
    )
  }, [items, query])

  useEffect(() => {
    setActiveIndex(0)
  }, [query])

  const current = useMemo(() => items.find((item) => item.value === value), [items, value])
  const displayText =
    viewMode === 'business' && current ? `${current.label} (${current.value})` : value
  const inputValue = open ? (touched ? query : value) : displayText

  const commit = (item: ReferenceItem) => {
    onChange(item.value)
    setOpen(false)
    setTouched(false)
    setQuery('')
  }

  return (
    <div className="relative">
      <input
        type="text"
        value={inputValue}
        disabled={disabled}
        title={title}
        onFocus={() => {
          setOpen(true)
          setTouched(false)
          setQuery('')
        }}
        onChange={(e) => {
          setTouched(true)
          setQuery(e.target.value)
          onChange(e.target.value)
        }}
        onBlur={() => {
          window.setTimeout(() => {
            setOpen(false)
            setTouched(false)
            setQuery('')
          }, 120)
        }}
        onKeyDown={(e) => {
          if (!open) return
          if (e.key === 'ArrowDown') {
            e.preventDefault()
            setActiveIndex((idx) => Math.min(idx + 1, Math.max(0, matched.length - 1)))
          } else if (e.key === 'ArrowUp') {
            e.preventDefault()
            setActiveIndex((idx) => Math.max(idx - 1, 0))
          } else if (e.key === 'Enter' && matched[activeIndex]) {
            e.preventDefault()
            commit(matched[activeIndex])
          } else if (e.key === 'Escape') {
            setOpen(false)
          }
        }}
        className={`h-7 min-w-[100px] w-full rounded border px-2 text-xs outline-none focus:border-[var(--accent-primary)] ${
          borderClassName ?? ''
        } ${disabled ? 'cursor-not-allowed opacity-60' : ''}`}
      />
      {open && matched.length > 0 && (
        <ul className="absolute z-30 mt-0.5 max-h-48 w-full min-w-[220px] overflow-auto rounded-md border border-[var(--border-subtle)] bg-[var(--bg-surface)] py-1 text-xs shadow-lg">
          {matched.slice(0, 50).map((item, idx) => (
            <li key={item.value}>
              <button
                type="button"
                onMouseDown={(e) => {
                  e.preventDefault()
                  commit(item)
                }}
                className={`flex w-full items-center justify-between gap-2 px-2 py-1 text-left ${
                  idx === activeIndex
                    ? 'bg-[var(--accent-primary-soft)] text-[var(--accent-primary)]'
                    : 'hover:bg-[var(--bg-surface-muted)]'
                }`}
              >
                <span className="truncate">
                  {item.label} · <span className="mono">{item.value}</span>
                </span>
                {item.badge && (
                  <span className="shrink-0 rounded bg-[var(--bg-surface-muted)] px-1 text-[10px] text-[var(--text-muted)]">
                    {item.badge}
                  </span>
                )}
              </button>
            </li>
          ))}
        </ul>
      )}
      {open && matched.length === 0 && (
        <div className="absolute z-30 mt-0.5 w-full min-w-[220px] rounded-md border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-2 py-1.5 text-[11px] text-[var(--text-muted)] shadow-lg">
          无匹配候选，可直接输入编码（由服务端统一校验）
        </div>
      )}
    </div>
  )
}
