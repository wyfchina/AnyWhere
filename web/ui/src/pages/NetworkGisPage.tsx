import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import type { EChartsOption } from 'echarts'
import L from 'leaflet'
import 'leaflet/dist/leaflet.css'
import {
  AlertTriangle,
  Compass,
  Layers,
  MapPin,
  Radio,
  Route,
  Save,
  Sparkles,
  Wifi,
  WifiOff,
  X,
} from 'lucide-react'
import { useEffect, useMemo, useRef, useState } from 'react'
import { apiClient } from '../api/client'
import type {
  GfaResponse,
  GisSite,
  OdMatrixResponse,
  ProjectItem,
  RunSnapshotSummary,
  ScenarioNode,
} from '../api/types'
import { EChartBox } from '../components/EChartBox'
import { useWorkspaceStore } from '../store/workspaceStore'

interface NetworkGisPageProps {
  project: ProjectItem | undefined
  scenarios: ScenarioNode[]
  runs: RunSnapshotSummary[]
}

type RightPanelTab = 'coverage' | 'gfa' | 'od'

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

const PROVIDER_LABELS: Record<string, string> = {
  graphhopper: 'GraphHopper + OSM 真实路网',
  osrm: 'OSRM 公路路网',
  haversine: '球面曲折兜底 (1.25x)',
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
      ctx.moveTo(size.x / 2, 0)
      ctx.lineTo(size.x / 2, size.y)
      ctx.moveTo(0, size.y / 2)
      ctx.lineTo(size.x, size.y / 2)
      ctx.stroke()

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
  const pushToast = useWorkspaceStore((s) => s.pushToast)
  const queryClient = useQueryClient()
  const isDark = theme === 'dark'

  const [scenarioId, setScenarioId] = useState<string>('')
  const [overlayRunId, setOverlayRunId] = useState<string>('')
  const [mapMode, setMapMode] = useState<'online' | 'offline'>('online')
  const [tileErrors, setTileErrors] = useState(0)
  const [speedKmh, setSpeedKmh] = useState(55)
  const [circuity, setCircuity] = useState(1.25)
  const [useRoadPolylines, setUseRoadPolylines] = useState(false)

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
  const [rightTab, setRightTab] = useState<RightPanelTab>('coverage')

  // 自主 GFA 状态
  const [gfaMode, setGfaMode] = useState<'fixed_k' | 'service_radius'>('fixed_k')
  const [gfaK, setGfaK] = useState<number>(3)
  const [gfaMaxHours, setGfaMaxHours] = useState<number>(8)
  const [gfaMinCovPct, setGfaMinCovPct] = useState<number>(95)
  const [gfaIncludeExisting, setGfaIncludeExisting] = useState<boolean>(false)
  const [gfaRatePerTonKm, setGfaRatePerTonKm] = useState<number>(0.45)
  const [gfaFixedCostWan, setGfaFixedCostWan] = useState<number>(120)
  const [showGfaOverlay, setShowGfaOverlay] = useState<boolean>(true)

  // OD 路网校准状态
  const [customGhUrl, setCustomGhUrl] = useState<string>('')

  const effectiveScenarioId = scenarioId || scenarios[0]?.scenario_id || ''

  const routingStatusQuery = useQuery({
    queryKey: ['routing-status', customGhUrl],
    queryFn: () =>
      apiClient.getRoutingStatus(customGhUrl.trim() ? { graphhopperUrl: customGhUrl.trim() } : undefined),
  })

  const gisQuery = useQuery({
    queryKey: [
      'gis-network',
      project?.project_id,
      effectiveScenarioId,
      overlayRunId,
      speedKmh,
      circuity,
      useRoadPolylines,
    ],
    queryFn: () =>
      apiClient.getGisNetwork({
        projectId: project!.project_id,
        scenarioId: effectiveScenarioId,
        runId: overlayRunId || null,
        speedKmh,
        circuityFactor: circuity,
        routingMode: useRoadPolylines ? 'auto' : 'haversine',
        includePolylines: useRoadPolylines,
      }),
    enabled: Boolean(project && effectiveScenarioId),
  })

  const gfaMutation = useMutation<GfaResponse, Error>({
    mutationFn: () =>
      apiClient.runGfa({
        project_id: project!.project_id,
        scenario_id: effectiveScenarioId,
        mode: gfaMode,
        k_facilities: gfaK,
        max_service_hours: gfaMaxHours,
        min_demand_coverage_pct: gfaMinCovPct,
        include_existing_dcs: gfaIncludeExisting,
        new_facilities_count: gfaIncludeExisting ? Math.max(1, gfaK) : null,
        transport_rate_cny_per_ton_km: gfaRatePerTonKm,
        fixed_facility_cost_cny_per_year: gfaFixedCostWan * 10_000,
        profile: 'truck',
        routing_mode: 'auto',
        solver_preference: 'AUTO',
        run_k_sweep: true,
        k_min: 1,
        k_max: 6,
        include_route_polylines: useRoadPolylines,
        graphhopper_url: customGhUrl.trim() || undefined,
      }),
    onSuccess: (res) => {
      setShowGfaOverlay(true)
      const s = res.result.summary
      pushToast(
        'success',
        `GFA 选址完成（${s.solver_name} · ${PROVIDER_LABELS[s.routing_provider] ?? s.routing_provider}）：推荐 ${s.facilities_count} 仓，年化总成本 ¥${(s.total_annual_cost_cny / 10_000).toFixed(1)} 万`,
      )
    },
    onError: (err) => pushToast('error', `GFA 选址求解失败：${err.message}`),
  })

  const odMatrixMutation = useMutation<OdMatrixResponse, Error, boolean>({
    mutationFn: (applyToScenario: boolean) =>
      apiClient.computeOdMatrix({
        project_id: project!.project_id,
        scenario_id: effectiveScenarioId,
        routing_mode: 'auto',
        profile: 'truck',
        graphhopper_url: customGhUrl.trim() || undefined,
        apply_to_scenario: applyToScenario,
        write_back_csv: false,
      }),
    onSuccess: (res) => {
      if (res.applied) {
        queryClient.invalidateQueries({ queryKey: ['gis-network'] })
        pushToast(
          'success',
          `已按 ${res.routing_provider} 更新 ${res.lanes_evaluated} 条通道里程与时效并入库（缓存命中 ${res.cache_hits}）`,
        )
      } else {
        pushToast(
          'success',
          `OD 测算完成（${res.routing_provider} · 共 ${res.lanes_evaluated} 条通道 · 缓存命中 ${res.cache_hits}）`,
        )
      }
    },
    onError: (err) => pushToast('error', `OD 矩阵测算失败：${err.message}`),
  })

  const mapContainerRef = useRef<HTMLDivElement | null>(null)
  const mapRef = useRef<L.Map | null>(null)
  const baseLayerRef = useRef<L.Layer | null>(null)
  const circlesLayerRef = useRef<L.LayerGroup | null>(null)
  const arcsLayerRef = useRef<L.LayerGroup | null>(null)
  const sitesLayerRef = useRef<L.LayerGroup | null>(null)
  const gfaLayerRef = useRef<L.LayerGroup | null>(null)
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
    gfaLayerRef.current = L.layerGroup().addTo(map)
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

    // 2. 运输弧线（优先绘制真实公路折线）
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
        const hasRoadGeometry = Boolean(arc.route_coords && arc.route_coords.length >= 2)
        if (useRoadPolylines && !hasRoadGeometry) continue
        const coords = hasRoadGeometry
          ? arc.route_coords!
          : [arc.origin_coord, arc.dest_coord]
        const distLabel = arc.road_distance_km ?? arc.distance_km
        const hrsLabel = arc.road_transit_hours ?? arc.transit_hours
        const line = L.polyline(coords, {
          color,
          weight: w,
          opacity: arc.disrupted || arc.has_stockout ? 0.85 : arc.shipped_qty > 0 ? 0.72 : 0.45,
          dashArray: arc.disrupted ? '5 4' : undefined,
        })
        line.bindTooltip(
          `<div style="font-size:11px"><strong>${arc.origin_site_id} → ${arc.dest_site_id}</strong><br/>距离 ${distLabel} km · 时效 ${hrsLabel} h${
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
      marker.on('click', () => {
        setSelectedSite(site)
        setRightTab('coverage')
      })
      marker.addTo(sitesGrp)
    }

    // 4. 自动视口对齐 bbox（零硬编码地图中心）
    const b = gis.bbox
    const roadCoords = useRoadPolylines
      ? gis.arcs.flatMap((arc) => arc.route_coords && arc.route_coords.length >= 2 ? arc.route_coords : [])
      : []
    const bKey = `${gis.project_id}:${b.min_lat}:${b.max_lat}:${b.min_lon}:${b.max_lon}:${useRoadPolylines}`
    if (fittedBboxKeyRef.current !== bKey) {
      fittedBboxKeyRef.current = bKey
      if (roadCoords.length >= 2) {
        map.fitBounds(L.latLngBounds(roadCoords), { padding: [32, 32], maxZoom: 12 })
      } else {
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
    }
  }, [gisQuery.data, showArcs, showServiceAreas, enabledTypes, isDark, useRoadPolylines])

  // 渲染自主 GFA 选址推荐设施与客户分配连线叠加层
  useEffect(() => {
    const gfaGrp = gfaLayerRef.current
    if (!gfaGrp) return
    gfaGrp.clearLayers()

    const gfa = gfaMutation.data?.result
    if (!gfa || !showGfaOverlay) return

    for (const a of gfa.assignments) {
      const coords =
        a.route_coords && a.route_coords.length >= 2
          ? a.route_coords
          : [a.facility_coord, a.customer_coord]
      const seg = L.polyline(coords, {
        color: '#059669',
        weight: 1.8,
        opacity: 0.75,
        dashArray: '4 4',
      })
      seg.bindTooltip(
        `<div style="font-size:11px"><strong>GFA 分配：${a.facility_label} → ${a.customer_name}</strong><br/>运距 ${a.distance_km} km · 时效 ${a.transit_hours} h<br/>年化运费 ¥${(a.annual_transport_cost_cny / 10_000).toFixed(1)} 万</div>`,
        { sticky: true },
      )
      seg.addTo(gfaGrp)
    }

    for (const fac of gfa.facilities) {
      const marker = L.circleMarker([fac.latitude, fac.longitude], {
        radius: 10,
        fillColor: fac.is_existing ? '#0284c7' : '#10b981',
        color: '#ffffff',
        weight: 2.5,
        fillOpacity: 0.96,
      })
      marker.bindTooltip(
        `<div style="font-size:11px"><strong>[GFA 推荐] ${fac.label_zh}</strong><br/>临近枢纽：${fac.nearest_hub_zh} (${fac.nearest_hub_km} km)<br/>服务客户 ${fac.customers_served} 家 · 需求占比 ${fac.demand_share_pct}%<br/>平均运距 ${fac.avg_distance_km} km</div>`,
      )
      marker.addTo(gfaGrp)
    }
  }, [gfaMutation.data, showGfaOverlay])

  const relatedArcs = useMemo(() => {
    if (!selectedSite || !gisQuery.data) return []
    return gisQuery.data.arcs.filter(
      (a) => a.origin_site_id === selectedSite.site_id || a.dest_site_id === selectedSite.site_id,
    )
  }, [selectedSite, gisQuery.data])

  const sweepChartOption = useMemo<EChartsOption | null>(() => {
    const sweep = gfaMutation.data?.k_sweep
    if (!sweep || sweep.length === 0) return null
    return {
      tooltip: { trigger: 'axis' },
      legend: {
        data: ['年化运输成本(万)', '年化建仓固定费(万)', '8h需求覆盖率(%)'],
        textStyle: { color: isDark ? '#cbd5e1' : '#475569', fontSize: 11 },
      },
      grid: { left: 52, right: 52, top: 34, bottom: 26 },
      xAxis: {
        type: 'category',
        data: sweep.map((s) => `${s.k} 仓${s.recommended ? ' ★' : ''}`),
        axisLabel: { color: isDark ? '#94a3b8' : '#64748b', fontSize: 11 },
      },
      yAxis: [
        {
          type: 'value',
          name: '万元/年',
          axisLabel: { color: isDark ? '#94a3b8' : '#64748b', fontSize: 11 },
          splitLine: { lineStyle: { color: isDark ? 'rgba(148,163,184,0.1)' : '#e2e8f0' } },
        },
        {
          type: 'value',
          name: '覆盖率%',
          min: 0,
          max: 100,
          axisLabel: { color: isDark ? '#94a3b8' : '#64748b', fontSize: 11 },
          splitLine: { show: false },
        },
      ],
      series: [
        {
          name: '年化运输成本(万)',
          type: 'bar',
          stack: 'cost',
          barMaxWidth: 32,
          itemStyle: { color: '#3b82f6' },
          data: sweep.map((s) => Number((s.annual_transport_cost_cny / 10_000).toFixed(1))),
        },
        {
          name: '年化建仓固定费(万)',
          type: 'bar',
          stack: 'cost',
          barMaxWidth: 32,
          itemStyle: { color: '#94a3b8' },
          data: sweep.map((s) => Number((s.annual_facility_cost_cny / 10_000).toFixed(1))),
        },
        {
          name: '8h需求覆盖率(%)',
          type: 'line',
          yAxisIndex: 1,
          smooth: true,
          itemStyle: { color: '#10b981' },
          data: sweep.map((s) => Number(s.coverage_8h_pct.toFixed(1))),
        },
      ],
    }
  }, [gfaMutation.data, isDark])

  const gis = gisQuery.data
  const activeProviderId = routingStatusQuery.data?.active_provider ?? 'haversine'
  const isLiveRoadEngine = activeProviderId === 'graphhopper' || activeProviderId === 'osrm'

  return (
    <div className="flex flex-col gap-4 pb-4">
      {/* 顶部图层与路网控制工具条 */}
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

        {/* 右侧：路网状态 + 图层开关 + 在线/离线双模底图切换 */}
        <div className="flex flex-wrap items-center gap-2">
          <button
            type="button"
            onClick={() => setRightTab('od')}
            title="点击打开 OD 路网校准面板"
            className={`inline-flex h-8 items-center gap-1.5 rounded-md border px-2.5 font-medium cursor-pointer ${
              isLiveRoadEngine
                ? 'border-emerald-500/40 bg-emerald-500/10 text-emerald-700 dark:text-emerald-300'
                : 'border-[var(--border-subtle)] bg-[var(--bg-surface-muted)] text-[var(--text-secondary)]'
            }`}
          >
            <Compass className="h-3.5 w-3.5" />
            {routingStatusQuery.isLoading
              ? '路由服务检测中'
              : routingStatusQuery.isError
                ? '路由服务状态未知'
                : `路由服务：${PROVIDER_LABELS[activeProviderId] ?? activeProviderId}`}
          </button>

          <button
            type="button"
            onClick={() => {
              const next = !useRoadPolylines
              setUseRoadPolylines(next)
              if (next) setShowArcs(true)
            }}
            className={`inline-flex h-8 items-center gap-1.5 rounded-md border px-2.5 font-medium cursor-pointer ${
              useRoadPolylines
                ? 'border-emerald-500/50 bg-emerald-500/10 text-emerald-700 dark:text-emerald-300'
                : 'border-[var(--border-subtle)] text-[var(--text-secondary)]'
            }`}
          >
            <Route className="h-3.5 w-3.5" />
            {useRoadPolylines && gisQuery.isFetching ? '加载道路轨迹…' : '真实路径轨迹'}
          </button>
          {gis && (
            <span className="text-[var(--text-muted)]">
              {useRoadPolylines
                ? `当前结果：道路轨迹 ${gis.route_geometry_summary?.available ?? 0} 条 · 缺失 ${gis.route_geometry_summary?.unavailable ?? 0} 条`
                : '当前结果：直线连接 · 未请求道路几何'}
              {` · 服务覆盖率：${gis.service_area_routing === 'road' ? '道路时长' : '直线近似'}`}
            </span>
          )}
          {gisQuery.isError && useRoadPolylines && (
            <span className="text-[var(--danger)]">道路轨迹加载失败，请检查路由服务或重试</span>
          )}

          <button
            type="button"
            onClick={() => setShowServiceAreas(!showServiceAreas)}
            className={`inline-flex h-8 items-center gap-1.5 rounded-md border px-2.5 font-medium cursor-pointer ${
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
            className={`inline-flex h-8 items-center gap-1.5 rounded-md border px-2.5 font-medium cursor-pointer ${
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
              className={`inline-flex items-center gap-1 rounded px-2 py-1 font-medium cursor-pointer ${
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
              className={`inline-flex items-center gap-1 rounded px-2 py-1 font-medium cursor-pointer ${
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

      {/* 主体：沉浸式地图画布 + 右侧 3-Tab（服务圈 / 自主 GFA / OD 校准） */}
      <div className="grid grid-cols-1 gap-4 lg:grid-cols-[minmax(0,1fr)_380px] items-stretch">
        <div className="surface-card relative h-[520px] lg:h-[560px] overflow-hidden lg:col-span-1">
          <div
            ref={mapContainerRef}
            className={`h-full w-full ${mapMode === 'online' ? 'anylo-gis-online' : ''}`}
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
                  onClick={() => setEnabledTypes((prev) => ({ ...prev, [stype]: !active }))}
                  className={`inline-flex items-center gap-1.5 rounded px-2 py-1 font-medium transition-opacity cursor-pointer ${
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
            {gfaMutation.data && showGfaOverlay && (
              <span className="inline-flex items-center gap-1.5 rounded bg-emerald-500/15 px-2 py-1 font-medium text-emerald-700 dark:text-emerald-300">
                <span className="h-2.5 w-2.5 rounded-full bg-emerald-500" />
                GFA 推荐仓 ({gfaMutation.data.result.facilities.length})
              </span>
            )}
          </div>

          {tileErrors > 0 && mapMode === 'online' && (
            <div className="absolute bottom-3 left-3 z-[400] rounded-md border border-[var(--warning)] bg-[var(--bg-surface)] px-3 py-1.5 text-[11px] text-[var(--warning)]">
              部分在线瓦片加载受限，可一键切换至「离线经纬网格」
            </div>
          )}
        </div>

        {/* 右侧：3 个专业功能页签 */}
        <aside className="flex flex-col gap-3 lg:max-h-[560px] lg:overflow-y-auto pr-0.5">
          <div className="surface-card grid grid-cols-3 gap-1 p-1 text-xs">
            {(
              [
                ['coverage', '服务圈与节点'],
                ['gfa', '自主 GFA 选址'],
                ['od', 'OD 路网校准'],
              ] as Array<[RightPanelTab, string]>
            ).map(([tid, label]) => (
              <button
                key={tid}
                type="button"
                onClick={() => setRightTab(tid)}
                className={`rounded-md px-2 py-1.5 font-medium transition-colors cursor-pointer ${
                  rightTab === tid
                    ? 'bg-[var(--accent-primary)] text-white'
                    : 'text-[var(--text-secondary)] hover:text-[var(--text-primary)]'
                }`}
              >
                {label}
              </button>
            ))}
          </div>

          {rightTab === 'coverage' && (
            <>
              <div className="surface-card p-4">
                <h3 className="text-xs font-semibold text-[var(--text-primary)]">
                  4h–16h 服务覆盖估算
                </h3>
                <p className="mt-0.5 text-[11px] text-[var(--text-muted)]">
                  覆盖率按{gis?.service_area_routing === 'road' ? '道路时长' : '直线距离 × 曲折系数'}计算；地图圆圈为直线半径示意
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
                            (直线示意半径 {sa.straight_radius_km} km)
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
                      className="text-[var(--text-muted)] hover:text-[var(--text-primary)] cursor-pointer"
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
                              {arc.road_distance_km ?? arc.distance_km}km ·{' '}
                              {arc.road_transit_hours ?? arc.transit_hours}h
                            </span>
                          </div>
                        ))}
                      </div>
                    </div>
                  </div>
                )}
              </div>
            </>
          )}

          {rightTab === 'gfa' && (
            <div className="surface-card flex flex-1 flex-col gap-3 p-4 text-xs">
              <div className="flex items-center justify-between">
                <div className="flex items-center gap-1.5 font-semibold text-[var(--text-primary)]">
                  <Sparkles className="h-3.5 w-3.5 text-emerald-500" />
                  <span>自主绿地选址 (GFA)</span>
                </div>
                <span className="text-[11px] text-[var(--text-muted)]">Weiszfeld + MILP</span>
              </div>

              <div className="grid grid-cols-2 gap-2.5">
                <label className="col-span-2 space-y-1">
                  <span className="text-[11px] text-[var(--text-muted)]">优化模式</span>
                  <select
                    value={gfaMode}
                    onChange={(e) => setGfaMode(e.target.value as 'fixed_k' | 'service_radius')}
                    className="h-8 w-full rounded-md border border-[var(--border-subtle)] bg-[var(--bg-canvas)] px-2 outline-none"
                  >
                    <option value="fixed_k">固定仓数 p-Median（运费最小）</option>
                    <option value="service_radius">时效覆盖 Set Cover（仓数最少）</option>
                  </select>
                </label>

                {gfaMode === 'fixed_k' ? (
                  <label className="space-y-1">
                    <span className="text-[11px] text-[var(--text-muted)]">
                      {gfaIncludeExisting ? '新增仓数量' : '目标仓数 K'}
                    </span>
                    <input
                      type="number"
                      min={1}
                      max={15}
                      value={gfaK}
                      onChange={(e) => setGfaK(Math.max(1, Number(e.target.value) || 1))}
                      className="num h-8 w-full rounded-md border border-[var(--border-subtle)] bg-[var(--bg-canvas)] px-2 outline-none"
                    />
                  </label>
                ) : (
                  <>
                    <label className="space-y-1">
                      <span className="text-[11px] text-[var(--text-muted)]">服务半径 (小时)</span>
                      <input
                        type="number"
                        min={1}
                        max={48}
                        step={0.5}
                        value={gfaMaxHours}
                        onChange={(e) => setGfaMaxHours(Math.max(1, Number(e.target.value) || 8))}
                        className="num h-8 w-full rounded-md border border-[var(--border-subtle)] bg-[var(--bg-canvas)] px-2 outline-none"
                      />
                    </label>
                    <label className="space-y-1">
                      <span className="text-[11px] text-[var(--text-muted)]">覆盖率目标 (%)</span>
                      <input
                        type="number"
                        min={50}
                        max={100}
                        value={gfaMinCovPct}
                        onChange={(e) =>
                          setGfaMinCovPct(Math.min(100, Math.max(50, Number(e.target.value) || 95)))
                        }
                        className="num h-8 w-full rounded-md border border-[var(--border-subtle)] bg-[var(--bg-canvas)] px-2 outline-none"
                      />
                    </label>
                  </>
                )}

                <label className="space-y-1">
                  <span className="text-[11px] text-[var(--text-muted)]">干线费率 (元/吨公里)</span>
                  <input
                    type="number"
                    min={0.05}
                    max={5}
                    step={0.05}
                    value={gfaRatePerTonKm}
                    onChange={(e) => setGfaRatePerTonKm(Math.max(0.05, Number(e.target.value) || 0.45))}
                    className="num h-8 w-full rounded-md border border-[var(--border-subtle)] bg-[var(--bg-canvas)] px-2 outline-none"
                  />
                </label>

                <label className="space-y-1">
                  <span className="text-[11px] text-[var(--text-muted)]">单仓年固定费 (万元)</span>
                  <input
                    type="number"
                    min={0}
                    max={2000}
                    step={10}
                    value={gfaFixedCostWan}
                    onChange={(e) => setGfaFixedCostWan(Math.max(0, Number(e.target.value) || 0))}
                    className="num h-8 w-full rounded-md border border-[var(--border-subtle)] bg-[var(--bg-canvas)] px-2 outline-none"
                  />
                </label>

                <label className="col-span-2 flex items-center gap-2 text-[11px] text-[var(--text-secondary)]">
                  <input
                    type="checkbox"
                    checked={gfaIncludeExisting}
                    onChange={(e) => setGfaIncludeExisting(e.target.checked)}
                    className="rounded border-[var(--border-subtle)]"
                  />
                  保留现有 DC（在现状网络基础上增仓评估）
                </label>
              </div>

              <button
                type="button"
                onClick={() => gfaMutation.mutate()}
                disabled={gfaMutation.isPending || !effectiveScenarioId}
                className="inline-flex h-9 items-center justify-center gap-1.5 rounded-lg bg-emerald-600 px-3 text-xs font-medium text-white hover:bg-emerald-700 disabled:opacity-60 cursor-pointer"
              >
                <Sparkles className="h-3.5 w-3.5" />
                {gfaMutation.isPending ? '选址求解中…' : '运行自主 GFA 选址'}
              </button>

              {gfaMutation.data && (
                <div className="space-y-2.5 border-t border-[var(--border-subtle)] pt-3">
                  <div className="flex items-center justify-between text-[11px]">
                    <span className="font-medium text-[var(--text-primary)]">
                      推荐 {gfaMutation.data.result.summary.facilities_count} 仓 ·{' '}
                      {gfaMutation.data.result.summary.solver_name}
                    </span>
                    <label className="inline-flex items-center gap-1.5 text-[var(--text-secondary)]">
                      <input
                        type="checkbox"
                        checked={showGfaOverlay}
                        onChange={(e) => setShowGfaOverlay(e.target.checked)}
                      />
                      地图叠加方案
                    </label>
                  </div>

                  <div className="grid grid-cols-2 gap-2 rounded-md bg-[var(--bg-canvas)] p-2.5 text-[11px]">
                    <div>
                      <span className="text-[var(--text-muted)]">年化总成本：</span>
                      <span className="num font-semibold">
                        ¥{(gfaMutation.data.result.summary.total_annual_cost_cny / 10_000).toFixed(1)} 万
                      </span>
                    </div>
                    <div>
                      <span className="text-[var(--text-muted)]">加权平均运距：</span>
                      <span className="num font-semibold">
                        {gfaMutation.data.result.summary.weighted_avg_distance_km} km
                      </span>
                    </div>
                    <div>
                      <span className="text-[var(--text-muted)]">8h 需求覆盖率：</span>
                      <span className="num font-semibold text-emerald-600 dark:text-emerald-400">
                        {gfaMutation.data.result.summary.coverage_8h_pct}%
                      </span>
                    </div>
                    <div>
                      <span className="text-[var(--text-muted)]">路网引擎：</span>
                      <span className="mono">{gfaMutation.data.result.routing_provider}</span>
                    </div>
                  </div>

                  <div className="max-h-48 space-y-1.5 overflow-y-auto pr-1">
                    {gfaMutation.data.result.facilities.map((fac) => (
                      <div
                        key={fac.facility_id}
                        className="rounded border border-[var(--border-subtle)] p-2 text-[11px]"
                      >
                        <div className="flex items-center justify-between font-medium text-[var(--text-primary)]">
                          <span>{fac.label_zh}</span>
                          <span className="num text-emerald-600 dark:text-emerald-400">
                            占比 {fac.demand_share_pct}%
                          </span>
                        </div>
                        <div className="mt-0.5 flex justify-between text-[10px] text-[var(--text-muted)] num">
                          <span>
                            ({fac.latitude.toFixed(2)}, {fac.longitude.toFixed(2)}) · 近 {fac.nearest_hub_zh}
                          </span>
                          <span>
                            {fac.customers_served} 客 · 均距 {fac.avg_distance_km}km
                          </span>
                        </div>
                      </div>
                    ))}
                  </div>
                </div>
              )}
            </div>
          )}

          {rightTab === 'od' && (
            <div className="surface-card flex flex-1 flex-col gap-3 p-4 text-xs">
              <div className="flex items-center justify-between">
                <div className="flex items-center gap-1.5 font-semibold text-[var(--text-primary)]">
                  <Compass className="h-3.5 w-3.5 text-[var(--accent-primary)]" />
                  <span>OD 路网里程校准与缓存</span>
                </div>
                <span className="num text-[11px] text-[var(--text-muted)]">
                  缓存 {routingStatusQuery.data?.cache_entries ?? 0} 条
                </span>
              </div>

              <div className="space-y-1.5">
                {(routingStatusQuery.data?.providers ?? []).map((p) => (
                  <div
                    key={p.id}
                    className="flex items-center justify-between rounded border border-[var(--border-subtle)] px-2.5 py-1.5 text-[11px]"
                  >
                    <span className="font-medium text-[var(--text-primary)]">{p.label_zh}</span>
                    <span
                      className={
                        p.available
                          ? 'text-emerald-600 dark:text-emerald-400 font-medium'
                          : 'text-[var(--text-muted)]'
                      }
                    >
                      {p.available ? '已连接' : p.reason}
                    </span>
                  </div>
                ))}
              </div>

              <div className="flex gap-2">
                <input
                  type="text"
                  placeholder="可选 GraphHopper 地址 (默认 http://127.0.0.1:8989)"
                  value={customGhUrl}
                  onChange={(e) => setCustomGhUrl(e.target.value)}
                  className="h-8 flex-1 rounded-md border border-[var(--border-subtle)] bg-[var(--bg-canvas)] px-2 text-[11px] outline-none"
                />
                <button
                  type="button"
                  onClick={() => routingStatusQuery.refetch()}
                  className="h-8 rounded-md border border-[var(--border-subtle)] px-2.5 text-[11px] font-medium hover:border-[var(--accent-primary)] cursor-pointer"
                >
                  探测路网
                </button>
              </div>

              <div className="grid grid-cols-2 gap-2">
                <button
                  type="button"
                  onClick={() => odMatrixMutation.mutate(false)}
                  disabled={odMatrixMutation.isPending || !effectiveScenarioId}
                  className="inline-flex h-8 items-center justify-center gap-1 rounded-md bg-[var(--accent-primary)] px-2.5 text-[11px] font-medium text-white disabled:opacity-60 cursor-pointer"
                >
                  <Route className="h-3.5 w-3.5" />
                  {odMatrixMutation.isPending ? '测算中…' : '测算 OD 里程'}
                </button>
                <button
                  type="button"
                  onClick={() => odMatrixMutation.mutate(true)}
                  disabled={odMatrixMutation.isPending || !effectiveScenarioId}
                  className="inline-flex h-8 items-center justify-center gap-1 rounded-md border border-[var(--border-subtle)] bg-[var(--bg-surface-muted)] px-2.5 text-[11px] font-medium text-[var(--text-primary)] hover:border-[var(--accent-primary)] disabled:opacity-60 cursor-pointer"
                >
                  <Save className="h-3.5 w-3.5" />
                  回写当前场景库
                </button>
              </div>

              {odMatrixMutation.data && (
                <div className="space-y-2 border-t border-[var(--border-subtle)] pt-2.5">
                  <div className="flex justify-between text-[11px] text-[var(--text-muted)]">
                    <span>
                      引擎：<span className="mono text-[var(--text-primary)]">{odMatrixMutation.data.routing_provider}</span>
                    </span>
                    <span className="num">
                      {odMatrixMutation.data.lanes_evaluated} 通道 · 缓存命中 {odMatrixMutation.data.cache_hits}
                    </span>
                  </div>
                  <div className="max-h-56 overflow-y-auto rounded border border-[var(--border-subtle)]">
                    <table className="w-full text-[11px]">
                      <thead>
                        <tr className="border-b border-[var(--border-subtle)] bg-[var(--bg-surface-muted)] text-[var(--text-muted)]">
                          <th className="py-1.5 px-2 text-left font-medium">运输通道</th>
                          <th className="py-1.5 px-1.5 text-right font-medium">原距</th>
                          <th className="py-1.5 px-1.5 text-right font-medium">实测</th>
                          <th className="py-1.5 px-2 text-right font-medium">偏差</th>
                        </tr>
                      </thead>
                      <tbody>
                        {odMatrixMutation.data.rows.map((r) => (
                          <tr
                            key={`${r.lane_id}_${r.origin_site_id}_${r.dest_site_id}`}
                            className="border-b border-[var(--border-subtle)] last:border-b-0"
                          >
                            <td className="py-1.5 px-2 mono truncate max-w-[130px]">
                              {r.origin_site_id}→{r.dest_site_id}
                            </td>
                            <td className="py-1.5 px-1.5 text-right num text-[var(--text-muted)]">
                              {r.old_distance_km}
                            </td>
                            <td className="py-1.5 px-1.5 text-right num font-medium">
                              {r.new_distance_km}
                            </td>
                            <td className="py-1.5 px-2 text-right num text-[var(--text-secondary)]">
                              {r.delta_km >= 0 ? '+' : ''}
                              {r.delta_km} ({r.delta_pct}%)
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                </div>
              )}
            </div>
          )}
        </aside>
      </div>

      {/* 自主 GFA 仓数 K 肘部权衡曲线 */}
      {sweepChartOption && (
        <section className="surface-card p-4 space-y-2">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div>
              <h3 className="text-xs font-semibold text-[var(--text-primary)]">
                GFA 仓数 K 肘部权衡分析（年化运输成本 + 建仓固定成本 vs 8h 需求覆盖率）
              </h3>
              <p className="text-[11px] text-[var(--text-muted)]">
                标星号（★）代表当前费率与单仓固定成本口径下的年化总成本最低推荐仓数。
              </p>
            </div>
          </div>
          <EChartBox option={sweepChartOption} height={240} />
        </section>
      )}
    </div>
  )
}
