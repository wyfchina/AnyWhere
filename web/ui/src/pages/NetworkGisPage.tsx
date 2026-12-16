import { useQuery } from '@tanstack/react-query'
import L from 'leaflet'
import 'leaflet/dist/leaflet.css'
import { AlertTriangle, Layers, MapPin, Radio, Wifi, WifiOff, X } from 'lucide-react'
import { useEffect, useMemo, useRef, useState } from 'react'
import { apiClient } from '../api/client'
import type { GisSite, ProjectItem, RunSnapshotSummary, ScenarioNode } from '../api/types'
import { useWorkspaceStore } from '../store/workspaceStore'

interface NetworkGisPageProps {
  project: ProjectItem | undefined
  scenarios: ScenarioNode[]
  runs: RunSnapshotSummary[]
}

const SITE_COLORS: Record<string, string> = {
  SUPPLIER: '#64748b',
  FACTORY: '#4f46e5',
  DC: '#2563eb',
  CROSS_DOCK: '#0284c7',
  CUSTOMER: '#0d9488',
}

const SITE_LABELS: Record<string, string> = {
  SUPPLIER: '供应商',
  FACTORY: '生产工厂',
  DC: '分拨中心 (DC)',
  CROSS_DOCK: '越库枢纽',
  CUSTOMER: '末端客户',
}

const BAND_COLORS: Record<number, string> = {
  4: '#2563eb',
  8: '#3b82f6',
  12: '#6366f1',
  16: '#94a3b8',
}

/**
 * 离线矢量经纬网格图层：无互联网或内网交付环境下自动替代在线瓦片底图
 */
function createOfflineGridLayer(isDark: boolean): L.GridLayer {
  const OfflineGrid = L.GridLayer.extend({
    createTile(coords: L.Coords) {
      const tile = document.createElement('canvas')
      const size = this.getTileSize()
      tile.width = size.x
      tile.height = size.y
      const ctx = tile.getContext('2d')
      if (!ctx) return tile

      ctx.fillStyle = isDark ? '#0f1623' : '#f1f5f9'
      ctx.fillRect(0, 0, size.x, size.y)

      ctx.strokeStyle = isDark ? 'rgba(148,163,184,0.12)' : 'rgba(100,116,139,0.14)'
      ctx.lineWidth = 1
      ctx.beginPath()
      ctx.moveTo(0, 0)
      ctx.lineTo(size.x, 0)
      ctx.moveTo(0, 0)
      ctx.lineTo(0, size.y)
      // 次级细分十字线
      ctx.moveTo(size.x / 2, 0)
      ctx.lineTo(size.x / 2, size.y)
      ctx.moveTo(0, size.y / 2)
      ctx.lineTo(size.x, size.y / 2)
      ctx.stroke()

      // 计算瓦片左上角经纬度标注
      const n = Math.pow(2, coords.z)
      const lon = ((coords.x / n) * 360 - 180).toFixed(1)
      const latRad = Math.atan(Math.sinh(Math.PI * (1 - (2 * coords.y) / n)))
      const lat = ((latRad * 180) / Math.PI).toFixed(1)
      ctx.fillStyle = isDark ? 'rgba(148,163,184,0.45)' : 'rgba(71,85,105,0.45)'
      ctx.font = '10px monospace'
      ctx.fillText(`${lat}°, ${lon}°`, 6, 14)

      return tile
    },
  })
  return new (OfflineGrid as unknown as { new (): L.GridLayer })()
}

export function NetworkGisPage({ project, scenarios, runs }: NetworkGisPageProps) {
  const theme = useWorkspaceStore((s) => s.theme)
  const isDark = theme === 'dark'

  const [scenarioId, setScenarioId] = useState<string>('')
  const [overlayRunId, setOverlayRunId] = useState<string>('')
  const [mapMode, setMapMode] = useState<'online' | 'offline'>('online')
  const [tileErrors, setTileErrors] = useState(0)
  const [speedKmh, setSpeedKmh] = useState(55)
  const [circuity, setCircuity] = useState(1.25)

  const [showArcs, setShowArcs] = useState(true)
  const [showServiceAreas, setShowServiceAreas] = useState(true)
  const [enabledTypes, setEnabledTypes] = useState<Record<string, boolean>>({
    SUPPLIER: true,
    FACTORY: true,
    DC: true,
    CROSS_DOCK: true,
    CUSTOMER: true,
  })
  const [selectedSite, setSelectedSite] = useState<GisSite | null>(null)

  const effectiveScenarioId = scenarioId || scenarios[0]?.scenario_id || ''

  const gisQuery = useQuery({
    queryKey: ['gis-network', project?.project_id, effectiveScenarioId, overlayRunId, speedKmh, circuity],
    queryFn: () =>
      apiClient.getGisNetwork({
        projectId: project!.project_id,
        scenarioId: effectiveScenarioId,
        runId: overlayRunId || null,
        speedKmh,
        circuityFactor: circuity,
      }),
    enabled: Boolean(project && effectiveScenarioId),
  })

  const mapContainerRef = useRef<HTMLDivElement | null>(null)
  const mapRef = useRef<L.Map | null>(null)
  const baseLayerRef = useRef<L.Layer | null>(null)
  const circlesLayerRef = useRef<L.LayerGroup | null>(null)
  const arcsLayerRef = useRef<L.LayerGroup | null>(null)
  const sitesLayerRef = useRef<L.LayerGroup | null>(null)
  const fittedBboxKeyRef = useRef<string>('')

  // 初始化 Leaflet 容器
  useEffect(() => {
    const el = mapContainerRef.current
    if (!el) return
    const map = L.map(el, {
      center: [32, 114],
      zoom: 5,
      zoomControl: false,
      attributionControl: false,
    })
    L.control.zoom({ position: 'bottomright' }).addTo(map)
    circlesLayerRef.current = L.layerGroup().addTo(map)
    arcsLayerRef.current = L.layerGroup().addTo(map)
    sitesLayerRef.current = L.layerGroup().addTo(map)
    mapRef.current = map

    const ro = new ResizeObserver(() => map.invalidateSize())
    ro.observe(el)

    return () => {
      ro.disconnect()
      map.remove()
      mapRef.current = null
    }
  }, [])

  // 切换双模底图 + 响应主题色
  useEffect(() => {
    const map = mapRef.current
    if (!map) return
    if (baseLayerRef.current) {
      map.removeLayer(baseLayerRef.current)
      baseLayerRef.current = null
    }

    if (mapMode === 'offline') {
      baseLayerRef.current = createOfflineGridLayer(isDark).addTo(map)
      return
    }

    setTileErrors(0)
    const tileUrl = 'https://tile.openstreetmap.org/{z}/{x}/{y}.png'
    const tl = L.tileLayer(tileUrl, {
      maxZoom: 18,
    })
    let errCount = 0
    tl.on('tileerror', () => {
      errCount += 1
      setTileErrors(errCount)
      if (errCount >= 6) {
        setMapMode('offline')
      }
    })
    tl.addTo(map)
    baseLayerRef.current = tl
  }, [mapMode, isDark])

  // 渲染 4h-16h 服务区、弧线与站点
  useEffect(() => {
    const map = mapRef.current
    const circlesGrp = circlesLayerRef.current
    const arcsGrp = arcsLayerRef.current
    const sitesGrp = sitesLayerRef.current
    const gis = gisQuery.data
    if (!map || !circlesGrp || !arcsGrp || !sitesGrp || !gis) return

    circlesGrp.clearLayers()
    arcsGrp.clearLayers()
    sitesGrp.clearLayers()

    // 1. 4h / 8h / 12h / 16h 同心服务圈
    if (showServiceAreas) {
      const sortedBands = [...gis.service_areas].sort((a, b) => b.hours - a.hours)
      for (const hub of gis.hubs) {
        for (const band of sortedBands) {
          const col = BAND_COLORS[Math.round(band.hours)] ?? '#64748b'
          L.circle([hub.latitude, hub.longitude], {
            radius: band.straight_radius_km * 1000,
            color: col,
            weight: band.hours === 4 ? 1.5 : 1,
            dashArray: band.hours >= 12 ? '4 4' : undefined,
            fillColor: col,
            fillOpacity: band.hours === 4 ? 0.08 : 0.03,
            interactive: false,
          }).addTo(circlesGrp)
        }
      }
    }

    // 2. 运输弧线
    if (showArcs) {
      const maxFlow = Math.max(1, ...gis.arcs.map((a) => a.shipped_qty))
      for (const arc of gis.arcs) {
        const w = arc.shipped_qty > 0 ? 1.5 + (arc.shipped_qty / maxFlow) * 3.5 : 1.3
        const color =
          arc.disrupted || arc.has_stockout
            ? '#dc2626'
            : arc.shipped_qty > 0
              ? '#2563eb'
              : isDark
                ? '#475569'
                : '#94a3b8'
        const line = L.polyline([arc.origin_coord, arc.dest_coord], {
          color,
          weight: w,
          opacity: arc.disrupted || arc.has_stockout ? 0.85 : arc.shipped_qty > 0 ? 0.72 : 0.45,
          dashArray: arc.disrupted ? '5 4' : undefined,
        })
        line.bindTooltip(
          `<div style="font-size:11px"><strong>${arc.origin_site_id} → ${arc.dest_site_id}</strong><br/>距离 ${arc.distance_km} km · 时效 ${arc.transit_hours} h${
            arc.shipped_qty > 0 ? `<br/>发运量 ${arc.shipped_qty.toLocaleString()} pcs` : ''
          }${arc.disrupted ? '<br/><span style="color:#dc2626">受风险事件影响</span>' : ''}</div>`,
          { sticky: true },
        )
        line.addTo(arcsGrp)
      }
    }

    // 3. 网络实体节点
    for (const site of gis.sites) {
      if (enabledTypes[site.site_type] === false) continue
      const fill = SITE_COLORS[site.site_type] ?? '#64748b'
      const r =
        site.site_type === 'FACTORY' ? 8 : site.site_type === 'DC' || site.site_type === 'CROSS_DOCK' ? 7 : 5
      const marker = L.circleMarker([site.latitude, site.longitude], {
        radius: r,
        fillColor: fill,
        color: site.disrupted ? '#dc2626' : '#ffffff',
        weight: site.disrupted ? 2.5 : 1.5,
        fillOpacity: 0.95,
      })
      marker.bindTooltip(
        `<div style="font-size:11px"><strong>${site.site_id}</strong> · ${site.site_name}<br/>${SITE_LABELS[site.site_type] ?? site.site_type}${site.city ? ` (${site.city})` : ''}${
          site.disrupted ? '<br/><span style="color:#dc2626">已触发风险停产/断供事件</span>' : ''
        }</div>`,
      )
      marker.on('click', () => setSelectedSite(site))
      marker.addTo(sitesGrp)
    }

    // 4. 自动视口对齐 bbox（零硬编码地图中心）
    const b = gis.bbox
    const bKey = `${gis.project_id}:${b.min_lat}:${b.max_lat}:${b.min_lon}:${b.max_lon}`
    if (fittedBboxKeyRef.current !== bKey) {
      fittedBboxKeyRef.current = bKey
      const latPad = Math.max(0.5, (b.max_lat - b.min_lat) * 0.12)
      const lonPad = Math.max(0.5, (b.max_lon - b.min_lon) * 0.12)
      map.fitBounds(
        [
          [b.min_lat - latPad, b.min_lon - lonPad],
          [b.max_lat + latPad, b.max_lon + lonPad],
        ],
        { padding: [24, 24] },
      )
    }
  }, [gisQuery.data, showArcs, showServiceAreas, enabledTypes, isDark])

  const relatedArcs = useMemo(() => {
    if (!selectedSite || !gisQuery.data) return []
    return gisQuery.data.arcs.filter(
      (a) => a.origin_site_id === selectedSite.site_id || a.dest_site_id === selectedSite.site_id,
    )
  }, [selectedSite, gisQuery.data])

  const gis = gisQuery.data

  return (
    <div className="flex h-full min-h-[620px] flex-col gap-4">
      {/* 顶部图层控制工具条 */}
      <section className="surface-card flex flex-wrap items-center justify-between gap-3 p-3.5 text-xs">
        <div className="flex flex-wrap items-center gap-2.5">
          <div className="flex items-center gap-1.5">
            <span className="text-[var(--text-muted)]">情景</span>
            <select
              value={effectiveScenarioId}
              onChange={(e) => setScenarioId(e.target.value)}
              className="h-8 rounded-md border border-[var(--border-subtle)] bg-[var(--bg-canvas)] px-2.5 font-medium outline-none"
            >
              {scenarios.map((s) => (
                <option key={s.scenario_id} value={s.scenario_id}>
                  {s.scenario_id}
                </option>
              ))}
            </select>
          </div>

          <div className="flex items-center gap-1.5">
            <span className="text-[var(--text-muted)]">流量叠加</span>
            <select
              value={overlayRunId}
              onChange={(e) => setOverlayRunId(e.target.value)}
              className="h-8 rounded-md border border-[var(--border-subtle)] bg-[var(--bg-canvas)] px-2.5 outline-none"
            >
              <option value="">静态规划通道</option>
              {runs.map((r) => (
                <option key={r.run_id} value={r.run_id}>
                  {r.scenario_id} ({r.backend})
                </option>
              ))}
            </select>
          </div>

          <div className="flex items-center gap-1.5">
            <span className="text-[var(--text-muted)]">公路均速</span>
            <input
              type="number"
              min={20}
              max={100}
              value={speedKmh}
              onChange={(e) => setSpeedKmh(Number(e.target.value) || 55)}
              className="num h-8 w-16 rounded-md border border-[var(--border-subtle)] bg-[var(--bg-canvas)] px-2 outline-none"
            />
            <span className="text-[var(--text-muted)]">km/h · 曲折系数</span>
            <input
              type="number"
              step="0.05"
              min={1.0}
              max={2.0}
              value={circuity}
              onChange={(e) => setCircuity(Number(e.target.value) || 1.25)}
              className="num h-8 w-16 rounded-md border border-[var(--border-subtle)] bg-[var(--bg-canvas)] px-2 outline-none"
            />
          </div>
        </div>

        {/* 右侧：在线/离线双模底图切换 */}
        <div className="flex flex-wrap items-center gap-2">
          <button
            type="button"
            onClick={() => setShowServiceAreas(!showServiceAreas)}
            className={`inline-flex h-8 items-center gap-1.5 rounded-md border px-2.5 font-medium ${
              showServiceAreas
                ? 'border-[var(--accent-primary)] bg-[var(--accent-primary-soft)] text-[var(--accent-primary)]'
                : 'border-[var(--border-subtle)] text-[var(--text-secondary)]'
            }`}
          >
            <Radio className="h-3.5 w-3.5" />
            4h–16h 服务圈
          </button>

          <button
            type="button"
            onClick={() => setShowArcs(!showArcs)}
            className={`inline-flex h-8 items-center gap-1.5 rounded-md border px-2.5 font-medium ${
              showArcs
                ? 'border-[var(--accent-primary)] bg-[var(--accent-primary-soft)] text-[var(--accent-primary)]'
                : 'border-[var(--border-subtle)] text-[var(--text-secondary)]'
            }`}
          >
            <Layers className="h-3.5 w-3.5" />
            运输弧线
          </button>

          <div className="inline-flex rounded-md border border-[var(--border-subtle)] bg-[var(--bg-canvas)] p-0.5">
            <button
              type="button"
              onClick={() => setMapMode('online')}
              className={`inline-flex items-center gap-1 rounded px-2 py-1 font-medium ${
                mapMode === 'online'
                  ? 'bg-[var(--bg-surface)] text-[var(--text-primary)] shadow-xs'
                  : 'text-[var(--text-muted)]'
              }`}
            >
              <Wifi className="h-3 w-3" />
              在线极简底图
            </button>
            <button
              type="button"
              onClick={() => setMapMode('offline')}
              className={`inline-flex items-center gap-1 rounded px-2 py-1 font-medium ${
                mapMode === 'offline'
                  ? 'bg-[var(--bg-surface)] text-[var(--text-primary)] shadow-xs'
                  : 'text-[var(--text-muted)]'
              }`}
            >
              <WifiOff className="h-3 w-3" />
              离线经纬网格
            </button>
          </div>
        </div>
      </section>

      {/* 主体：沉浸式地图画布 + 悬浮图例 + 可选右侧节点检查卡 */}
      <div className="relative grid min-h-[430px] flex-1 grid-cols-1 gap-4 lg:grid-cols-[minmax(0,1fr)_320px]">
        <div className="surface-card relative min-h-[420px] overflow-hidden lg:col-span-1">
          <div
            ref={mapContainerRef}
            className={`h-full w-full min-h-[420px] ${mapMode === 'online' ? 'anylo-gis-online' : ''}`}
          />

          {/* 实体图例与筛选浮窗 */}
          <div className="absolute top-3 left-3 z-[400] flex flex-wrap gap-1.5 rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-header)] p-2 text-[11px] backdrop-blur">
            {Object.entries(SITE_LABELS).map(([stype, label]) => {
              const count = (gis?.sites ?? []).filter((s) => s.site_type === stype).length
              if (count === 0) return null
              const active = enabledTypes[stype] !== false
              return (
                <button
                  key={stype}
                  type="button"
                  onClick={() =>
                    setEnabledTypes((prev) => ({ ...prev, [stype]: !active }))
                  }
                  className={`inline-flex items-center gap-1.5 rounded px-2 py-1 font-medium transition-opacity ${
                    active ? 'opacity-100' : 'opacity-45'
                  }`}
                >
                  <span
                    className="h-2.5 w-2.5 rounded-full"
                    style={{ backgroundColor: SITE_COLORS[stype] ?? '#64748b' }}
                  />
                  <span>{label}</span>
                  <span className="num text-[var(--text-muted)]">({count})</span>
                </button>
              )
            })}
          </div>

          {tileErrors > 0 && mapMode === 'online' && (
            <div className="absolute bottom-3 left-3 z-[400] rounded-md border border-[var(--warning)] bg-[var(--bg-surface)] px-3 py-1.5 text-[11px] text-[var(--warning)]">
              部分在线瓦片加载受限，可一键切换至「离线经纬网格」
            </div>
          )}
        </div>

        {/* 右侧：站点检查器 + 4h-16h 服务圈覆盖统计 */}
        <aside className="flex flex-col gap-4">
          {/* 4h - 16h 公路服务区覆盖率 */}
          <div className="surface-card p-4">
            <h3 className="text-xs font-semibold text-[var(--text-primary)]">
              4h–16h 公路服务覆盖圈测算
            </h3>
            <p className="mt-0.5 text-[11px] text-[var(--text-muted)]">
              以枢纽（DC/工厂）为中心，按均速 {speedKmh} km/h ÷ 曲折系数 {circuity} 核算
            </p>
            <div className="mt-3 space-y-2.5">
              {(gis?.service_areas ?? []).map((sa) => (
                <div key={sa.hours} className="space-y-1 text-xs">
                  <div className="flex items-center justify-between">
                    <span className="inline-flex items-center gap-1.5 font-medium">
                      <span
                        className="h-2 w-2 rounded-full"
                        style={{ backgroundColor: BAND_COLORS[Math.round(sa.hours)] ?? '#64748b' }}
                      />
                      <span className="num">{sa.hours}h 服务圈</span>
                      <span className="num text-[11px] text-[var(--text-muted)]">
                        (直线 {sa.straight_radius_km} km)
                      </span>
                    </span>
                    <span className="num font-semibold">
                      {sa.demand_coverage_pct.toFixed(1)}% 需求
                    </span>
                  </div>
                  <div className="h-1.5 w-full overflow-hidden rounded-full bg-[var(--bg-surface-muted)]">
                    <div
                      className="h-full rounded-full"
                      style={{
                        width: `${Math.min(100, sa.demand_coverage_pct)}%`,
                        backgroundColor: BAND_COLORS[Math.round(sa.hours)] ?? '#2563eb',
                      }}
                    />
                  </div>
                  <div className="num flex justify-between text-[10px] text-[var(--text-muted)]">
                    <span>
                      覆盖客户 {sa.customers_covered}/{sa.customers_total}
                    </span>
                    <span>公路里程 {sa.road_radius_km} km</span>
                  </div>
                </div>
              ))}
            </div>
          </div>

          {/* 节点点击明细检查 */}
          <div className="surface-card flex-1 p-4">
            <div className="flex items-center justify-between border-b border-[var(--border-subtle)] pb-2.5">
              <div className="flex items-center gap-1.5 text-xs font-semibold">
                <MapPin className="h-3.5 w-3.5 text-[var(--accent-primary)]" />
                <span>节点详情检查</span>
              </div>
              {selectedSite && (
                <button
                  type="button"
                  onClick={() => setSelectedSite(null)}
                  className="text-[var(--text-muted)] hover:text-[var(--text-primary)]"
                >
                  <X className="h-3.5 w-3.5" />
                </button>
              )}
            </div>

            {!selectedSite ? (
              <div className="py-8 text-center text-xs text-[var(--text-muted)]">
                点击地图上任意站点节点，查看坐标、月台资源及关联运输线
              </div>
            ) : (
              <div className="mt-3 space-y-2.5 text-xs">
                <div>
                  <div className="flex items-center gap-2">
                    <span className="mono font-semibold">{selectedSite.site_id}</span>
                    {selectedSite.disrupted && (
                      <span className="inline-flex items-center gap-1 rounded bg-[var(--danger-soft)] px-1.5 py-0.5 text-[10px] font-medium text-[var(--danger)]">
                        <AlertTriangle className="h-3 w-3" />
                        风险事件节点
                      </span>
                    )}
                  </div>
                  <div className="mt-0.5 text-[var(--text-secondary)]">{selectedSite.site_name}</div>
                </div>

                <div className="grid grid-cols-2 gap-2 rounded-md bg-[var(--bg-canvas)] p-2.5 text-[11px]">
                  <div>
                    <span className="text-[var(--text-muted)]">类型：</span>
                    <span>{SITE_LABELS[selectedSite.site_type] ?? selectedSite.site_type}</span>
                  </div>
                  <div>
                    <span className="text-[var(--text-muted)]">地区：</span>
                    <span>{selectedSite.city || selectedSite.region || '-'}</span>
                  </div>
                  <div>
                    <span className="text-[var(--text-muted)]">经纬度：</span>
                    <span className="num">
                      {selectedSite.latitude.toFixed(2)}, {selectedSite.longitude.toFixed(2)}
                    </span>
                  </div>
                  <div>
                    <span className="text-[var(--text-muted)]">装卸月台：</span>
                    <span className="num">{selectedSite.dock_gates_count ?? '-'}</span>
                  </div>
                </div>

                <div>
                  <div className="mb-1.5 text-[11px] font-semibold text-[var(--text-secondary)]">
                    关联运输通道（{relatedArcs.length} 条）
                  </div>
                  <div className="max-h-40 space-y-1 overflow-y-auto pr-1">
                    {relatedArcs.map((arc) => (
                      <div
                        key={`${arc.origin_site_id}-${arc.dest_site_id}`}
                        className="flex items-center justify-between rounded border border-[var(--border-subtle)] px-2 py-1 text-[11px]"
                      >
                        <span className="mono truncate">
                          {arc.origin_site_id} → {arc.dest_site_id}
                        </span>
                        <span className="num shrink-0 text-[var(--text-muted)]">
                          {arc.distance_km}km · {arc.transit_hours}h
                        </span>
                      </div>
                    ))}
                  </div>
                </div>
              </div>
            )}
          </div>
        </aside>
      </div>
    </div>
  )
}
