"""物流枢纽城市参考坐标库（用于 GFA 绿地选址候选点补全与中文地名锚定）。"""

from __future__ import annotations

from dataclasses import dataclass

from engine.etl.clustering import haversine_km


@dataclass(frozen=True)
class HubCity:
    """物流枢纽城市坐标条目。"""

    name_zh: str
    city_en: str
    region: str
    country: str
    latitude: float
    longitude: float


LOGISTICS_HUB_CITIES: tuple[HubCity, ...] = (
    # 华东物流枢纽
    HubCity("上海", "Shanghai", "East", "China", 31.2304, 121.4737),
    HubCity("苏州", "Suzhou", "East", "China", 31.2989, 120.5853),
    HubCity("无锡", "Wuxi", "East", "China", 31.4912, 120.3119),
    HubCity("常州", "Changzhou", "East", "China", 31.8112, 119.9741),
    HubCity("南京", "Nanjing", "East", "China", 32.0603, 118.7969),
    HubCity("南通", "Nantong", "East", "China", 31.9802, 120.8943),
    HubCity("徐州", "Xuzhou", "East", "China", 34.2044, 117.2857),
    HubCity("杭州", "Hangzhou", "East", "China", 30.2741, 120.1551),
    HubCity("宁波", "Ningbo", "East", "China", 29.8683, 121.5440),
    HubCity("金华(义乌)", "Jinhua", "East", "China", 29.0792, 119.6474),
    HubCity("温州", "Wenzhou", "East", "China", 27.9943, 120.6994),
    HubCity("嘉兴", "Jiaxing", "East", "China", 30.7468, 120.7555),
    HubCity("合肥", "Hefei", "East", "China", 31.8206, 117.2272),
    HubCity("芜湖", "Wuhu", "East", "China", 31.3529, 118.4329),
    HubCity("济南", "Jinan", "East", "China", 36.6512, 117.1201),
    HubCity("青岛", "Qingdao", "East", "China", 36.0671, 120.3826),
    HubCity("临沂", "Linyi", "East", "China", 35.1047, 118.3564),
    HubCity("福州", "Fuzhou", "East", "China", 26.0745, 119.2965),
    HubCity("厦门", "Xiamen", "East", "China", 24.4798, 118.0894),
    HubCity("泉州", "Quanzhou", "East", "China", 24.8741, 118.6757),
    HubCity("南昌", "Nanchang", "East", "China", 28.6829, 115.8582),
    # 华北枢纽
    HubCity("北京", "Beijing", "North", "China", 39.9042, 116.4074),
    HubCity("天津", "Tianjin", "North", "China", 39.3434, 117.3616),
    HubCity("廊坊", "Langfang", "North", "China", 39.5380, 116.6838),
    HubCity("石家庄", "Shijiazhuang", "North", "China", 38.0428, 114.5149),
    HubCity("唐山", "Tangshan", "North", "China", 39.6309, 118.1802),
    HubCity("太原", "Taiyuan", "North", "China", 37.8706, 112.5489),
    HubCity("呼和浩特", "Hohhot", "North", "China", 40.8424, 111.7492),
    # 华中枢纽
    HubCity("郑州", "Zhengzhou", "Central", "China", 34.7466, 113.6254),
    HubCity("洛阳", "Luoyang", "Central", "China", 34.6197, 112.4540),
    HubCity("武汉", "Wuhan", "Central", "China", 30.5928, 114.3055),
    HubCity("襄阳", "Xiangyang", "Central", "China", 32.0089, 112.1224),
    HubCity("宜昌", "Yichang", "Central", "China", 30.6919, 111.2865),
    HubCity("长沙", "Changsha", "Central", "China", 28.2282, 112.9388),
    HubCity("岳阳", "Yueyang", "Central", "China", 29.3571, 113.1289),
    # 华南枢纽
    HubCity("广州", "Guangzhou", "South", "China", 23.1291, 113.2644),
    HubCity("深圳", "Shenzhen", "South", "China", 22.5431, 114.0579),
    HubCity("东莞", "Dongguan", "South", "China", 23.0207, 113.7518),
    HubCity("佛山", "Foshan", "South", "China", 23.0215, 113.1214),
    HubCity("惠州", "Huizhou", "South", "China", 23.1118, 114.4162),
    HubCity("珠海", "Zhuhai", "South", "China", 22.2710, 113.5767),
    HubCity("南宁", "Nanning", "South", "China", 22.8170, 108.3665),
    HubCity("海口", "Haikou", "South", "China", 20.0174, 110.3492),
    # 西南枢纽
    HubCity("成都", "Chengdu", "Southwest", "China", 30.5728, 104.0668),
    HubCity("重庆", "Chongqing", "Southwest", "China", 29.5630, 106.5516),
    HubCity("绵阳", "Mianyang", "Southwest", "China", 31.4675, 104.6791),
    HubCity("贵阳", "Guiyang", "Southwest", "China", 26.6477, 106.6302),
    HubCity("昆明", "Kunming", "Southwest", "China", 25.0389, 102.7183),
    # 西北枢纽
    HubCity("西安", "Xi'an", "Northwest", "China", 34.3416, 108.9398),
    HubCity("宝鸡", "Baoji", "Northwest", "China", 34.3619, 107.2373),
    HubCity("兰州", "Lanzhou", "Northwest", "China", 36.0611, 103.8343),
    HubCity("银川", "Yinchuan", "Northwest", "China", 38.4872, 106.2309),
    HubCity("乌鲁木齐", "Urumqi", "Northwest", "China", 43.8256, 87.6168),
    # 东北枢纽
    HubCity("沈阳", "Shenyang", "Northeast", "China", 41.8057, 123.4315),
    HubCity("大连", "Dalian", "Northeast", "China", 38.9140, 121.6147),
    HubCity("长春", "Changchun", "Northeast", "China", 43.8171, 125.3235),
    HubCity("哈尔滨", "Harbin", "Northeast", "China", 45.8038, 126.5350),
    # 国际物流与制造枢纽（跨境与全球案例兼容）
    HubCity("法兰克福", "Frankfurt", "HE", "Germany", 50.1109, 8.6821),
    HubCity("汉堡", "Hamburg", "HH", "Germany", 53.5511, 9.9937),
    HubCity("柏林", "Berlin", "BE", "Germany", 52.5200, 13.4050),
    HubCity("慕尼黑", "Munich", "BY", "Germany", 48.1351, 11.5820),
    HubCity("鹿特丹", "Rotterdam", "ZH", "Netherlands", 51.9244, 4.4777),
    HubCity("新加坡", "Singapore", "SG", "Singapore", 1.3521, 103.8198),
    HubCity("东京", "Tokyo", "Kanto", "Japan", 35.6762, 139.6503),
    HubCity("芝加哥", "Chicago", "IL", "USA", 41.8781, -87.6298),
    HubCity("达拉斯", "Dallas", "TX", "USA", 32.7767, -96.7970),
    HubCity("洛杉矶", "Los Angeles", "CA", "USA", 34.0522, -118.2437),
)


def find_nearest_hub_city(lat: float, lon: float) -> tuple[HubCity, float]:
    """查找距离给定经纬度最近的参考枢纽城市及其大圆距离（km）。"""
    best_city = LOGISTICS_HUB_CITIES[0]
    best_km = float("inf")
    for city in LOGISTICS_HUB_CITIES:
        d = haversine_km(lat, lon, city.latitude, city.longitude)
        if d < best_km:
            best_km = d
            best_city = city
    return best_city, round(best_km, 2)


def select_hub_candidates_in_bbox(
    min_lat: float,
    max_lat: float,
    min_lon: float,
    max_lon: float,
    pad_deg: float = 1.5,
    limit: int = 24,
) -> list[HubCity]:
    """筛选位于地理包络框（含缓冲边距）内的枢纽城市作为 GFA 备选位置。"""
    lo_lat = min_lat - pad_deg
    hi_lat = max_lat + pad_deg
    lo_lon = min_lon - pad_deg
    hi_lon = max_lon + pad_deg
    matched = [
        city
        for city in LOGISTICS_HUB_CITIES
        if lo_lat <= city.latitude <= hi_lat and lo_lon <= city.longitude <= hi_lon
    ]
    if len(matched) <= limit:
        return matched
    # 超出上限时按围绕中心点均匀抽样保留覆盖面
    center_lat = 0.5 * (min_lat + max_lat)
    center_lon = 0.5 * (min_lon + max_lon)
    matched.sort(key=lambda c: haversine_km(center_lat, center_lon, c.latitude, c.longitude))
    step = max(1, len(matched) // limit)
    return matched[::step][:limit]
