import argparse
import heapq
import json
import math
import random
import time
import xml.etree.ElementTree as ET
from collections import defaultdict
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from sensors import ROOT

def distance(a, b):
    lat1, lat2 = map(math.radians, (a[0], b[0]))
    dlat = lat2 - lat1
    dlon = math.radians(b[1] - a[1])
    h = math.sin(dlat / 2)**2 + math.cos(lat1)*math.cos(lat2)*math.sin(dlon / 2)**2
    return 12742000 * math.asin(min(1, math.sqrt(h)))

class Graph:
    def __init__(self, osm):
        self.nodes = {o["id"]: (o["lat"], o["lon"]) for o in osm["elements"] if o["type"] == "node"}
        self.edges = {}
        self.links = defaultdict(list)
        for way in osm["elements"]:
            if way["type"] != "way":
                continue
            tags = way.get("tags", {})
            if tags.get("foot", tags.get("access", "")) in {"no", "private", "customers"}:
                continue
            for index, (a, b) in enumerate(zip(way["nodes"], way["nodes"][1:])):
                if a == b or a not in self.nodes or b not in self.nodes:
                    continue
                length = distance(self.nodes[a], self.nodes[b])
                if not length:
                    continue
                edge = f"{way['id']}:{index}"
                self.edges[edge] = (a, b, length)
                if tags.get("oneway:foot") != "-1":
                    self.links[a].append((b, edge))
                if tags.get("oneway:foot") not in {"yes", "1", "true"}:
                    self.links[b].append((a, edge))
        used = {node for a, b, _ in self.edges.values() for node in (a, b)}
        self.nodes = {node: self.nodes[node] for node in used}
        if not self.edges:
            raise ValueError("OSM data contains no eligible walking segments")
        # 가장 큰 연결망: 출발·도착 정점은 여기서만 고릅니다(끊긴 작은 조각에 붙으면 경로가 없으므로).
        neighbours = defaultdict(set)
        for a, b, _ in self.edges.values():
            neighbours[a].add(b)
            neighbours[b].add(a)
        seen, largest = set(), set()
        for start in self.nodes:
            if start in seen:
                continue
            component, stack = {start}, [start]
            seen.add(start)
            while stack:
                for nxt in neighbours[stack.pop()]:
                    if nxt not in seen:
                        seen.add(nxt)
                        component.add(nxt)
                        stack.append(nxt)
            if len(component) > len(largest):
                largest = component
        self.main = largest

    def snap(self, point):
        node = min(self.main, key=lambda n: distance(point, self.nodes[n]))
        if distance(point, self.nodes[node]) > 150:   # 반경 1km 안 무작위 지점 400개 모두 연결되는 거리
            raise ValueError("선택한 좌표 150m 이내에 연결된 보행로가 없습니다.")
        return node

    def edge_distance(self, edge, point):
        """좌표에서 간선(선분)까지의 최단 거리(m)."""
        scale = math.cos(math.radians(point[0]))
        a, b, _ = self.edges[edge]
        x, y = self.nodes[a]
        x, y = x-point[0], (y-point[1])*scale
        vx = self.nodes[b][0]-self.nodes[a][0]
        vy = (self.nodes[b][1]-self.nodes[a][1])*scale
        part = max(0, min(1, -(x*vx+y*vy)/(vx*vx+vy*vy)))
        return 111195 * math.hypot(x+part*vx, y+part*vy)

    def nearest_edge(self, point):
        edge = min(self.edges, key=lambda e: self.edge_distance(e, point))
        return edge if self.edge_distance(edge, point) <= 50 else None

    def edges_within(self, point, radius):
        """좌표에서 radius(m) 이내에 있는 간선 {간선: 거리(m)}."""
        # 위·경도 사각 범위로 먼저 거른 뒤 정확한 거리를 계산합니다.
        dlat = radius / 111195
        dlon = radius / (111195 * math.cos(math.radians(point[0])))
        result = {}
        for edge, (a, b, _) in self.edges.items():
            (alat, alon), (blat, blon) = self.nodes[a], self.nodes[b]
            if (min(alat, blat) > point[0]+dlat or max(alat, blat) < point[0]-dlat or
                    min(alon, blon) > point[1]+dlon or max(alon, blon) < point[1]-dlon):
                continue
            gap = self.edge_distance(edge, point)
            if gap <= radius:
                result[edge] = gap
        return result

    def candidates(self, point, radius=40):
        """출발·도착 후보 정점 {정점: 직선 거리(m)}.

        가장 가까운 정점 하나만 쓰면, OSM에서 끝이 끊긴 보도(sidewalk)에 붙어 한참 돌아가는 경로가 나옵니다.
        반경 안의 연결망 정점을 모두 후보로 두고, 거기까지 걷는 거리를 비용에 더해 경로 탐색이 고르게 합니다.
        """
        ranked = sorted((distance(point, self.nodes[n]), n) for n in self.main)
        if not ranked or ranked[0][0] > 150:
            raise ValueError("선택한 좌표 150m 이내에 연결된 보행로가 없습니다.")
        limit = max(radius, ranked[0][0] + 15)
        return {node: gap for gap, node in ranked if gap <= limit}

    def path(self, start, goal, weights, astar=False):
        return self.route({start: 0}, {goal: 0}, weights, astar)

    def route(self, starts, goals, weights, astar=False):
        """여러 출발 후보 {정점: 시작 비용} → 여러 도착 후보 {정점: 마무리 비용} 중 총비용이 가장 작은 경로."""
        targets = [self.nodes[g] for g in goals]
        def estimate(node):
            return min(distance(self.nodes[node], t) for t in targets)/1.8 if astar else 0
        queue = [(cost + estimate(node), cost, node) for node, cost in starts.items()]
        heapq.heapify(queue)
        costs = dict(starts)
        previous = {}
        visited = 0
        best = None
        while queue:
            priority, cost, node = heapq.heappop(queue)
            if cost != costs[node]:
                continue
            if best is not None and priority >= best[0]:
                break
            visited += 1
            if node in goals and (best is None or cost + goals[node] < best[0]):
                best = (cost + goals[node], node)
            for target, edge in self.links[node]:
                candidate = cost + weights[edge]
                if candidate < costs.get(target, math.inf):
                    costs[target] = candidate
                    previous[target] = node, edge
                    heapq.heappush(queue, (candidate + estimate(target), candidate, target))
        if best is None:
            return None
        node = best[1]
        nodes, edges = [node], []
        while node in previous:
            node, edge = previous[node]
            nodes.append(node)
            edges.append(edge)
        return nodes[::-1], edges[::-1], best[0], visited

    def benchmark(self, weights):
        rng = random.Random(120)
        chosen = set()
        totals = [0, 0]
        visits = [0, 0]
        consistent = True
        nodes = sorted(self.nodes)
        for _ in range(10000):
            if len(chosen) == 100 or len(nodes) < 2:
                break
            a, b = rng.sample(nodes, 2)
            if (a,b) in chosen:
                continue
            started = time.perf_counter()
            dijkstra = self.path(a,b,weights)
            d_time = time.perf_counter()-started
            if not dijkstra:
                continue
            started = time.perf_counter()
            astar = self.path(a,b,weights,True)
            totals[1] += time.perf_counter()-started
            totals[0] += d_time
            visits[0] += dijkstra[3]
            visits[1] += astar[3] if astar else 0
            consistent &= bool(astar and math.isclose(dijkstra[2],astar[2],rel_tol=1e-9,abs_tol=1e-8))
            chosen.add((a,b))
        return {"pairs": len(chosen), "consistent": consistent if chosen else None,
                "mean_ms": [1000*t/max(1,len(chosen)) for t in totals],
                "visited": visits,
                "use_astar": len(chosen)==100 and consistent and totals[1]<=totals[0]}

HIGHWAYS = {"footway","path","pedestrian","steps","living_street","residential",
            "service","unclassified","tertiary","secondary","primary","track","cycleway"}

def convert_osm(source, output):
    root = ET.parse(source).getroot()
    ways = []
    nodes = set()
    for way in root.findall("way"):
        tags = {tag.attrib["k"]:tag.attrib["v"] for tag in way.findall("tag")}
        if tags.get("highway") not in HIGHWAYS:
            continue
        ids = [int(n.attrib["ref"]) for n in way.findall("nd")]
        ways.append(dict(type="way", id=int(way.attrib["id"]), tags=tags, nodes=ids))
        nodes.update(ids)
    points = [dict(type="node",id=int(n.attrib["id"]),lat=float(n.attrib["lat"]),lon=float(n.attrib["lon"]))
              for n in root.findall("node") if int(n.attrib["id"]) in nodes]
    raw = {"elements":points+ways}
    graph = Graph(raw)
    output.parent.mkdir(parents=True,exist_ok=True)
    output.write_text(json.dumps(raw,ensure_ascii=False,separators=(",",":")),encoding="utf-8")
    print(f"{len(graph.nodes)} nodes, {len(graph.edges)} walking segments")

def within_boundary(point, boundary, holes=True):
    """holes=False면 안쪽 구멍(건물 등)을 무시하고 바깥 경계만으로 캠퍼스 안인지 판단합니다."""
    y,x = point
    def inside(ring):
        hit = False
        for (a,b),(c,d) in zip(ring,ring[1:]):
            if (b>y)!=(d>y) and x<(c-a)*(y-b)/(d-b)+a:
                hit = not hit
        return hit
    polygons = boundary["coordinates"]
    if boundary["type"]=="Polygon":
        polygons = [polygons]
    return any(inside(shape[0]) and not (holes and any(inside(hole) for hole in shape[1:])) for shape in polygons)

CAMPUS_MARGIN_M = 50

def on_campus(point, boundary, margin=CAMPUS_MARGIN_M):
    """캠퍼스 바깥 경계 안이거나 경계선에서 margin(m) 이내면 캠퍼스로 봅니다(정문 등 출입구 포함)."""
    if within_boundary(point, boundary, holes=False):
        return True
    lat, lon = point
    ky = 111320.0
    kx = ky * math.cos(math.radians(lat))
    polygons = boundary["coordinates"] if boundary["type"]=="MultiPolygon" else [boundary["coordinates"]]
    for shape in polygons:
        ring = shape[0]
        for (x1,y1),(x2,y2) in zip(ring, ring[1:]):
            ax, ay = (x1-lon)*kx, (y1-lat)*ky
            dx, dy = (x2-x1)*kx, (y2-y1)*ky
            t = max(0.0, min(1.0, -(ax*dx+ay*dy)/((dx*dx+dy*dy) or 1.0)))
            if math.hypot(ax+t*dx, ay+t*dy) <= margin:
                return True
    return False

def osm_download(bounds, output):
    south, west, north, east = bounds
    if not (-90 <= south < north <= 90 and -180 <= west < east <= 180):
        raise ValueError("Expected south west north east")
    region = ",".join(map(str,bounds))
    query = ('[out:json][timeout:60];way["highway"~'
             '"^(footway|path|pedestrian|steps|living_street|residential|service|unclassified|tertiary|secondary|primary|track|cycleway)$"]'
             f'({region});(._;>;);out body;')
    request = Request("https://overpass-api.de/api/interpreter",
                      urlencode({"data":query}).encode(),
                      headers={"User-Agent":"CampusComfortStudentProject/1.0"})
    with urlopen(request, timeout=90) as response:
        raw = json.load(response)
    graph = Graph(raw)
    output.parent.mkdir(parents=True, exist_ok=True)
    temp = output.with_suffix(".tmp")
    temp.write_text(json.dumps(raw),encoding="utf-8")
    temp.replace(output)
    print(f"{len(graph.nodes)} nodes, {len(graph.edges)} walking segments")

if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("bounds",nargs=4,type=float,metavar="BOUND")
    parser.add_argument("--output",type=Path,default=ROOT/"data/osm.json")
    args = parser.parse_args()
    osm_download(args.bounds,args.output)

