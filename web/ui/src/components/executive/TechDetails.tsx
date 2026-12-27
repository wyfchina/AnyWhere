import { useState, type ReactNode } from 'react'

/** 工程细节折叠块：job_id / 版本哈希 / 原始口径 / 技术说明默认收起。 */
export function TechDetails({
  title = '查看技术细节',
  children,
}: {
  title?: string
  children: ReactNode
}) {
  const [open, setOpen] = useState(false)
  return (
    <div className="mt-2">
      <button
        type="button"
        onClick={() => setOpen((prev) => !prev)}
        className="text-[11px] text-[var(--text-muted)] underline decoration-dotted underline-offset-2 hover:text-[var(--text-secondary)]"
      >
        {open ? '收起技术细节' : title}
      </button>
      {open ? (
        <div className="mt-1.5 rounded-[var(--radius-sm)] bg-[var(--bg-surface-muted)] p-2 text-[11px] leading-relaxed text-[var(--text-secondary)]">
          {children}
        </div>
      ) : null}
    </div>
  )
}
