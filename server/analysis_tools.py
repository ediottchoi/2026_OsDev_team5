import argparse
import json
import sqlite3
import statistics
from collections import defaultdict
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path

from graph import Graph
from calibration import fit
from sensors import ROOT, KST, database, date_time, sensor_id, settings

def evaluate(db, start, end):
    cutoff = end - 7*86400
    if cutoff <= start:
        raise ValueError("Provide training observations before the final seven days")
    rows = db.execute("""SELECT sensor,w.timestamp,avg(r.temp),w.temp FROM reading r
        JOIN weather w ON w.timestamp=CAST(r.timestamp/3600 AS INTEGER)*3600
        WHERE r.mode='direct' AND r.timestamp>=? AND r.timestamp<? AND r.temp BETWEEN -40 AND 60
        AND NOT (r.sensor IN ('sensor 31','sensor 32') AND r.temp=0)
        GROUP BY sensor,w.timestamp ORDER BY w.timestamp""",(start,end)).fetchall()
    training, by_sensor, errors = defaultdict(list),defaultdict(list),defaultdict(list)
    for sensor,t,actual,kma in rows:
        dt = datetime.fromtimestamp(t,KST)
        key = sensor,dt.hour,dt.weekday()>=5
        if t < cutoff:
            training[key].append(actual-kma)
            by_sensor[sensor].append((t,actual-kma))
            continue
        if len(training[key])>=5:
            change = statistics.mean(training[key])
        else:
            recent = [v for day,v in by_sensor[sensor] if t-7*86400<=day]
            change = statistics.median(recent) if recent else 0
        errors[sensor].append((abs(kma+change-actual),abs(kma-actual)))
    return {s:dict(hours=len(e),mae=statistics.mean(x for x,_ in e),
                   asos_only_mae=statistics.mean(y for _,y in e)) for s,e in errors.items()}

def audit(db):
    path = ROOT/settings().get("graph","osm/gaesin-1km.json")
    graph = Graph(json.loads(path.read_text(encoding="utf-8-sig")))
    neighbors = defaultdict(set)
    for a,b,_ in graph.edges.values():
        neighbors[a].add(b)
        neighbors[b].add(a)
    unseen,components = set(graph.nodes), []
    while unseen:
        root=unseen.pop()
        component,queue=[root],[root]
        while queue:
            for neighbor in neighbors[queue.pop()] & unseen:
                unseen.remove(neighbor)
                component.append(neighbor)
                queue.append(neighbor)
        components.append(component)
    components.sort(key=len,reverse=True)
    positions = defaultdict(list)
    for sensor,lat,lon in db.execute("SELECT sensor,lat,lon FROM installation"):
        positions[sensor].append((lat,lon))
    mappings = {}
    for sensor in (f"sensor {i:02d}" for i in range(1,35)):
        points = positions[sensor]
        matches = sorted({graph.nearest_edge(p) or "" for p in points})
        mappings[sensor] = {"status":"missing" if not matches else "conflict" if len(set(points))>1 else
                            "mapped" if matches[0] else "beyond_50m","candidate_segment_ids":matches}
    return dict(nodes=len(graph.nodes),edges=len(graph.edges),sensors=mappings,
                components=[dict(nodes=len(part),example_osm_node=min(part),
                                 example_point=graph.nodes[min(part)]) for part in components])

def backup(db, path):
    path.parent.mkdir(parents=True,exist_ok=True)
    with closing(sqlite3.connect(path)) as target:
        db.backup(target)
        if target.execute("PRAGMA quick_check").fetchone()[0] != "ok":
            raise ValueError("Backup integrity check failed")

if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    actions = parser.add_subparsers(dest="action",required=True)
    validation = actions.add_parser("evaluate")
    validation.add_argument("start")
    validation.add_argument("end")
    actions.add_parser("audit")
    model = actions.add_parser("fit")
    model.add_argument("start")
    model.add_argument("end")
    model.add_argument("--split")
    model.add_argument("--output",type=Path)
    save = actions.add_parser("backup")
    save.add_argument("path",type=Path)
    args = parser.parse_args()
    with closing(database()) as db:
        if args.action=="backup":
            backup(db,args.path)
        elif args.action=="fit":
            start, end = date_time(args.start), date_time(args.end)
            split = date_time(args.split) if args.split else end-7*86400
            result = fit(db,start,split,end)
            payload = json.dumps(result,indent=2)
            if args.output:
                args.output.parent.mkdir(parents=True,exist_ok=True)
                temporary = args.output.with_suffix(args.output.suffix+".tmp")
                temporary.write_text(payload,encoding="utf-8")
                temporary.replace(args.output)
            print(payload)
        else:
            result = audit(db) if args.action=="audit" else evaluate(db,date_time(args.start),date_time(args.end))
            print(json.dumps(result,indent=2))

