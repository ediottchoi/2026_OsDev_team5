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

    def snap(self, point):
        node = min(self.nodes, key=lambda n: distance(point, self.nodes[n]))
        if distance(point, self.nodes[node]) > 50:
            raise ValueError("선택한 좌표 50m 이내에 보행로 정점이 없습니다.")
        return node

    def nearest_edge(self, point):
        scale = math.cos(math.radians(point[0]))
        def gap(edge):
            a, b, _ = self.edges[edge]
            x, y = self.nodes[a]
            x, y = x-point[0], (y-point[1])*scale
            vx = self.nodes[b][0]-self.nodes[a][0]
            vy = (self.nodes[b][1]-self.nodes[a][1])*scale
            part = max(0, min(1, -(x*vx+y*vy)/(vx*vx+vy*vy)))
            return 111195 * math.hypot(x+part*vx, y+part*vy)
        edge = min(self.edges, key=gap)
        return edge if gap(edge) <= 50 else None

    def path(self, start, goal, weights, astar=False):
        queue = [(0, 0, start)]
        costs = {start: 0}
        previous = {}
        visited = 0
        while queue:
            _, cost, node = heapq.heappop(queue)
            if cost != costs[node]:
                continue
            visited += 1
            if node == goal:
                nodes, edges = [goal], []
                while node != start:
                    node, edge = previous[node]
                    nodes.append(node)
                    edges.append(edge)
                return nodes[::-1], edges[::-1], cost, visited
            for target, edge in self.links[node]:
                candidate = cost + weights[edge]
                if candidate < costs.get(target, math.inf):
                    costs[target] = candidate
                    previous[target] = node, edge
                    heuristic = distance(self.nodes[target], self.nodes[goal])/1.8 if astar else 0
                    heapq.heappush(queue, (candidate+heuristic, candidate, target))
        return None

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

def within_boundary(point, boundary):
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
    return any(inside(shape[0]) and not any(inside(hole) for hole in shape[1:]) for shape in polygons)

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

