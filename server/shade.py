"""건물 그림자로 보행로 구간별 그늘 비율(0~1)을 계산합니다.

- 건물: osm/buildings.json (OpenStreetMap 건물 윤곽·높이·층수)
- 태양 위치: 날짜·시각으로 계산 (NOAA 근사식, 오차 약 1° 이내)
- 그림자: 건물 윤곽을 태양 반대 방향으로 높이 ÷ tan(태양 고도)만큼 끌어 만든 영역
- 그늘 비율: 구간을 4m 간격으로 나눈 점 중 그림자 안에 든 비율
나무·지형·구름은 반영하지 않습니다.
"""
import json
import math

import numpy as np

from sensors import ROOT

SAMPLE_M = 4.0           # 구간을 나누는 간격(m)
MIN_ELEVATION = 3.0      # 이보다 해가 낮으면(밤·일출·일몰) 그늘 효과 없음
MAX_SHADOW_RATIO = 12.0  # 그림자 길이 ÷ 건물 높이의 상한 (해가 아주 낮을 때)
BUCKET_SEC = 600         # 같은 10분 안에서는 그림자를 다시 계산하지 않음
LEVEL_HEIGHT_M = 3.5
LOW_TYPES = {"greenhouse", "garage", "garages", "shed", "roof", "carport", "kiosk"}
CACHE_SIZE = 8


def building_height(item, default=10.0):
    """height(m) → levels × 3.5m → 종류별 기본값 순서로 높이를 정합니다."""
    for key, scale in (("height", 1.0), ("levels", LEVEL_HEIGHT_M)):
        text = str(item.get(key, "")).lower().replace("m", " ").split()
        try:
            value = float(text[0]) if text else 0.0
        except ValueError:
            continue
        if value > 0:
            return value * scale
    return 4.0 if item.get("building") in LOW_TYPES else default


def sun_position(timestamp, lat, lon):
    """Unix 시각의 태양 (고도°, 방위각°: 북쪽 0°에서 시계 방향)."""
    rad = math.pi / 180
    n = timestamp / 86400 + 2440587.5 - 2451545.0
    mean_lon = (280.460 + 0.9856474 * n) % 360
    anomaly = ((357.528 + 0.9856003 * n) % 360) * rad
    ecliptic = (mean_lon + 1.915 * math.sin(anomaly) + 0.020 * math.sin(2 * anomaly)) * rad
    tilt = (23.439 - 0.0000004 * n) * rad
    right_ascension = math.atan2(math.cos(tilt) * math.sin(ecliptic), math.cos(ecliptic))
    declination = math.asin(math.sin(tilt) * math.sin(ecliptic))
    sidereal = (18.697374558 + 24.06570982441908 * n) % 24
    hour_angle = (sidereal * 15 + lon) * rad - right_ascension
    phi = lat * rad
    elevation = math.asin(math.sin(phi) * math.sin(declination)
                          + math.cos(phi) * math.cos(declination) * math.cos(hour_angle))
    azimuth = math.atan2(-math.sin(hour_angle),
                         math.tan(declination) * math.cos(phi) - math.sin(phi) * math.cos(hour_angle))
    return elevation / rad, (azimuth / rad) % 360


def _inside(x, y, polygon):
    """점들(x, y 배열)이 다각형 안에 있는지 (짝홀 규칙)."""
    inside = np.zeros(x.shape, bool)
    px, py = polygon[:, 0], polygon[:, 1]
    qx, qy = np.roll(px, 1), np.roll(py, 1)
    with np.errstate(divide="ignore", invalid="ignore"):
        for x1, y1, x2, y2 in zip(px, py, qx, qy):
            crosses = (y1 > y) != (y2 > y)
            inside ^= crosses & (x < (x2 - x1) * (y - y1) / (y2 - y1) + x1)
    return inside


class ShadeModel:
    def __init__(self, graph, buildings, default_height=10.0):
        self.graph = graph
        lats = [lat for lat, _ in graph.nodes.values()]
        lons = [lon for _, lon in graph.nodes.values()]
        self.origin = (sum(lats) / len(lats), sum(lons) / len(lons))
        self.kx = 111195 * math.cos(math.radians(self.origin[0]))
        self.ky = 111195
        self.edges = list(graph.edges)
        xs, ys, owners, counts = [], [], [], []
        for index, edge in enumerate(self.edges):
            a, b, length = graph.edges[edge]
            (ax, ay), (bx, by) = self._xy(*graph.nodes[a]), self._xy(*graph.nodes[b])
            count = max(1, round(length / SAMPLE_M))
            for step in range(count):
                part = (step + 0.5) / count
                xs.append(ax + (bx - ax) * part)
                ys.append(ay + (by - ay) * part)
                owners.append(index)
            counts.append(count)
        self.x, self.y = np.array(xs), np.array(ys)
        self.owner, self.counts = np.array(owners), np.array(counts, float)
        self.buildings = []
        for item in buildings:
            outline = [self._xy(lat, lon) for lon, lat in item.get("outline", [])]
            if len(outline) >= 3:
                self.buildings.append((np.array(outline), building_height(item, default_height)))
        self._cache = {}

    def _xy(self, lat, lon):
        return (lon - self.origin[1]) * self.kx, (lat - self.origin[0]) * self.ky

    def fractions(self, timestamp):
        """{구간 id: 그늘 비율}. 해가 낮거나 졌으면 None (그늘이 의미 없음)."""
        bucket = int(timestamp // BUCKET_SEC)
        if bucket in self._cache:
            return self._cache[bucket]
        middle = (bucket + 0.5) * BUCKET_SEC
        elevation, azimuth = sun_position(middle, *self.origin)
        result = None
        if elevation > MIN_ELEVATION:
            ratio = min(MAX_SHADOW_RATIO, 1 / math.tan(math.radians(elevation)))
            direction = -np.array([math.sin(math.radians(azimuth)), math.cos(math.radians(azimuth))]) * ratio
            shaded = np.zeros(self.x.shape, bool)
            for outline, height in self.buildings:
                moved = outline + direction * height
                both = np.vstack((outline, moved))
                (minx, miny), (maxx, maxy) = both.min(axis=0), both.max(axis=0)
                candidates = np.nonzero(~shaded & (self.x >= minx) & (self.x <= maxx)
                                        & (self.y >= miny) & (self.y <= maxy))[0]
                if not candidates.size:
                    continue
                x, y = self.x[candidates], self.y[candidates]
                hit = _inside(x, y, outline) | _inside(x, y, moved)
                for i in range(len(outline)):
                    j = (i + 1) % len(outline)
                    hit |= _inside(x, y, np.array([outline[i], outline[j], moved[j], moved[i]]))
                shaded[candidates[hit]] = True
            share = np.bincount(self.owner, weights=shaded, minlength=len(self.edges)) / self.counts
            result = {edge: round(float(value), 3) for edge, value in zip(self.edges, share)}
        if len(self._cache) >= CACHE_SIZE:
            self._cache.pop(next(iter(self._cache)))
        self._cache[bucket] = result
        return result


_model = None


_model_key = None


def shade_fractions(graph, timestamp, cfg):
    """설정에 따라 그늘 비율을 돌려줍니다. 꺼져 있거나 건물 파일이 없으면 None.

    건물 파일을 고치면 서버를 다시 켜지 않아도 다음 계산부터 반영됩니다.
    """
    global _model, _model_key
    options = cfg.get("shade", {})
    if options.get("enabled", True) is False:
        return None
    path = ROOT / options.get("buildings_file", "osm/buildings.json")
    if not path.exists():
        return None
    key = (id(graph), path.stat().st_mtime, options.get("default_height_m", 10.0))
    if _model is None or _model_key != key:
        buildings = json.loads(path.read_text(encoding="utf-8-sig")).get("buildings", [])
        _model = ShadeModel(graph, buildings, options.get("default_height_m", 10.0))
        _model_key = key
    return _model.fractions(timestamp)


def shade_multiplier(shade_fraction, temp, cfg, factor=None):
    """기온에 따라 더우면 그늘, 추우면 햇볕을 선호하도록 구간 비용에 곱할 배수와 선호 방향.

    더울 때(기온 > hot_start_c, 기본 20℃): 햇볕 구간에 배수를 곱하고, hot_full_c(25℃)에서 sun_factor(1.2)가 됩니다.
      1 + (sun_factor − 1) × min(1, (기온 − 20) ÷ 5) × 햇볕 비율
    추울 때(기온 < cold_start_c, 기본 15℃): 그늘 구간에 배수를 곱하고, cold_full_c(5℃)에서 shadow_factor(1.2)가 됩니다.
      1 + (shadow_factor − 1) × min(1, (15 − 기온) ÷ 10) × 그늘 비율
    15~20℃에서는 그늘을 따지지 않습니다. 경계에서 갑자기 바뀌지 않도록 기온에 따라 서서히 커집니다.
    근거: 한국인이 쾌적하다고 느끼는 체감 온도는 UTCI 18~24℃(대구·창원 현장 조사)이고, 햇볕은 체감 온도를
    약 4℃ 올립니다(24 − 4 = 20℃). 보행자는 기온 25℃ 무렵부터 그늘을 찾습니다. 추위 쪽은 근거가 약해 완만하게 둡니다.
    factor를 주면 sun_factor·shadow_factor 대신 그 값을 씁니다(1이면 그늘 무시).
    """
    if shade_fraction is None or temp is None:
        return 1.0, None
    options = cfg.get("shade", {})
    hot_start, hot_full = float(options.get("hot_start_c", 20.0)), float(options.get("hot_full_c", 25.0))
    cold_start, cold_full = float(options.get("cold_start_c", 15.0)), float(options.get("cold_full_c", 5.0))
    if temp > hot_start:
        preference, strength, avoided = "shade", options.get("sun_factor", 1.2), 1 - shade_fraction
        ramp = min(1.0, (temp - hot_start) / max(hot_full - hot_start, 1e-9))
    elif temp < cold_start:
        preference, strength, avoided = "sun", options.get("shadow_factor", 1.2), shade_fraction
        ramp = min(1.0, (cold_start - temp) / max(cold_start - cold_full, 1e-9))
    else:
        return 1.0, None
    strength = max(1.0, float(strength if factor is None else factor))
    return 1 + (strength - 1) * ramp * avoided, preference
