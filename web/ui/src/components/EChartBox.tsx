import { useEffect, useRef } from 'react'
import * as echarts from 'echarts'
import type { EChartsOption } from 'echarts'
import { useWorkspaceStore } from '../store/workspaceStore'

interface EChartBoxProps {
  option: EChartsOption
  height?: number | string
  className?: string
}

export function EChartBox({ option, height = 300, className = '' }: EChartBoxProps) {
  const containerRef = useRef<HTMLDivElement | null>(null)
  const chartRef = useRef<echarts.ECharts | null>(null)
  const theme = useWorkspaceStore((s) => s.theme)

  useEffect(() => {
    const el = containerRef.current
    if (!el) return
    const instance = echarts.init(el)
    chartRef.current = instance

    const ro = new ResizeObserver(() => {
      instance.resize()
    })
    ro.observe(el)

    return () => {
      ro.disconnect()
      instance.dispose()
      chartRef.current = null
    }
  }, [])

  useEffect(() => {
    const instance = chartRef.current
    if (!instance) return
    const isDark = theme === 'dark'
    const textColor = isDark ? '#cbd5e1' : '#475569'
    const rawLegend = option.legend
    const themedLegend = Array.isArray(rawLegend)
      ? rawLegend.map((lg) => ({
          ...lg,
          textStyle: { color: textColor, ...(lg.textStyle ?? {}) },
        }))
      : rawLegend
        ? {
            ...rawLegend,
            textStyle: { color: textColor, ...(rawLegend.textStyle ?? {}) },
          }
        : undefined

    const themedOption: EChartsOption = {
      backgroundColor: 'transparent',
      textStyle: {
        color: textColor,
        fontFamily: 'Inter, "PingFang SC", "Microsoft YaHei", sans-serif',
      },
      ...option,
      ...(themedLegend ? { legend: themedLegend } : {}),
    }
    instance.setOption(themedOption, { notMerge: true })
  }, [option, theme])

  return (
    <div
      ref={containerRef}
      style={{ height: typeof height === 'number' ? `${height}px` : height, width: '100%' }}
      className={className}
    />
  )
}
