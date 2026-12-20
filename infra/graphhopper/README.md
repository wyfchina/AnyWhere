# Anylo 自主路网服务（GraphHopper + OpenStreetMap）部署指南

本目录提供 GraphHopper 容器配置。部署后可通过本机 API 提供：
- 真实公路里程与货车行驶耗时（支持 `truck` / `car` 车型策略）
- GFA 绿地选址的候选中心路网吸附（`/nearest`）与 OD 成本矩阵
- GIS 界面真实公路折线轨迹绘制（`/route`）

## 1. 路网数据

当前 `sandbox_24w` 的站点跨江苏、浙江、河北、山东、湖北、湖南、安徽、广东、上海、北京和天津。仅使用沪苏提取会导致武汉、天津、北京及华南/华中供应商超出图边界。当前部署数据由 Geofabrik 省级提取拼接，另加入河南、江西以保留跨省干线连接：

`anhui`, `beijing`, `guangdong`, `hebei`, `henan`, `hubei`, `hunan`, `jiangsu`, `jiangxi`, `shandong`, `shanghai`, `tianjin`, `zhejiang`。

2026-12-20 数据文件位于本地 `data/`（不纳入 Git）：

- 导入文件：`region-corridor-turn-aware-2026-12-20.osm.pbf`（保留机动车道路类别、引用节点及转向限制关系）
- 完整省级合并源：`region-corridor-2026-12-20.osm.pbf`
- 各省原始文件：`corridor-source-2026-12-20/`
- GraphHopper 图缓存：`corridor-gh-flex-2026-12-20/`

源数据来自 <https://download.geofabrik.de/asia/china/>。更新路网时应下载同一时间快照的上述省份文件，再使用 `osmium merge` 合并；接着仅保留 GraphHopper 配置可接入的机动车道路 `highway` 类型，最后把导入文件名、缓存目录和 `ANYLO_ROUTING_CACHE_NAMESPACE` 同步更新。不要覆盖 `default-gh` 或 `region-latest.osm.pbf`，以便回滚。

本次精简 PBF 含 4,492,918 条道路、16,485 条转向限制关系；OSM 边界为经度 108.3494–122.9359、纬度 20.2246–42.6454。这是数据范围检查，不替代每个站点的道路吸附和 OD 路由验证。

## 2. 启动 GraphHopper

```powershell
docker compose -f infra/graphhopper/docker-compose.yml up -d
```

当前走廊图不预构建 CH 索引，避免 13 省路网在 CH 收缩阶段长时间占用 CPU；truck custom profile 本来就使用 flex 路由，car/van 也使用 flex 路由。配置分配 `8GB` JVM 堆，缓存显式写入 `data/corridor-gh-flex-2026-12-20/`，不会复用先前的 `data/default-gh/` 沪苏旧图。需要以全部场景车道的实际路由耗时确认无 CH 的服务延迟可接受。

## 3. 健康验证

```powershell
curl http://127.0.0.1:8989/health
curl "http://127.0.0.1:8989/route?point=31.2304,121.4737&point=32.0603,118.7969&profile=truck&ch.disable=true&points_encoded=false"
```

truck profile 使用 custom weighting，未建立 CH 索引，调用时须传 `ch.disable=true`。当前 car profile 也使用 flex 路由。GraphHopper 独立部署成功不代表 Anylo 求解主链已接入；接线阶段还需在 provider 中设置 profile/参数，并验证失败时不会静默降级为直线估算。

当前本地演示图只覆盖江苏、上海及相邻边界，不适用于全国范围的干线 OD。正式基准比较还需冻结车型约束、路线偏好和共同计时定义。

## 4. 环境变量覆盖（可选）

若 GraphHopper 部署在独立服务器而非本机 `8989` 端口，可在启动 Anylo 前设置：

- `ANYLO_GRAPHHOPPER_URL=http://<host>:8989`
- `ANYLO_OSRM_URL=http://<host>:5000`
- `ANYLO_ROUTING_CACHE_DB=<path>/routing_cache.sqlite`
- `ANYLO_ROUTING_CACHE_NAMESPACE=<map-snapshot-id>`：地图 PBF/GraphHopper graph-cache 或 routing options 更新时必须更换该值，隔离旧 OD 缓存；当前默认值对应 `china-corridor-geofabrik-2026-12-20-gh9.0-flex-v1`。

快循环和 Monte Carlo API 使用严格真实路由：当前 `auto` 只选择 GraphHopper，服务不可用或路径失败会阻止求解，不会改用 OSRM/Haversine。末端 `van` 当前明确复用 `car` profile；厂际使用 `truck` profile。truck 尚无 CH，Anylo 请求会带 `ch.disable=true`。GraphHopper 配置中 truck custom model 仅体现速度/道路优先级规则，不能据此认为已覆盖所有货车限高、限重和禁行法规。
