import json
import logging
import math
import statistics
import shutil
import threading
import time
from collections import defaultdict
from contextlib import asynccontextmanager, closing
from datetime import datetime
from uuid import uuid4

from fastapi import FastAPI, HTTPException
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from graph import Graph, distance
from analysis_tools import backup
from calibration import feature_row, hourly_readings, load_models, predict
from weather import sync_weather
from sensors import KST, ROOT, PublicAPI, co2_type, database, sensor_id, settings

log = logging.getLogger(__name__)
SERVICE_CENTER = (36.62816455, 127.4567312)   # 개신캠퍼스 경계의 중심
SERVICE_RADIUS_M = 1000
SENSOR_RADIUS_M = 80     # 센서 온도가 영향을 주는 반경(m). 0이면 기존처럼 가장 가까운 간선 하나에만 반영

def iso(timestamp):
    return datetime.fromtimestamp(timestamp, KST).isoformat()

def datasets(db, now):
    rows = db.execute("""SELECT sensor,mode,timestamp,temp,co2 FROM reading
                         WHERE timestamp >= ? AND timestamp <= ? ORDER BY sensor,timestamp""",
                      (now-1860,now))
    values = defaultdict(list)
    last = {}
    for sensor, mode, stamp, temp, co2 in rows:
        if co2 is not None and not 400 <= co2 <= 60000:
            co2 = None
        if temp is not None and -40 <= temp <= 60 and not (temp == 0 and sensor in {"sensor 31","sensor 32"}):
            previous = last.get(sensor)
            if not previous or stamp-previous[0]>60 or abs(temp-previous[1])<=5:
                last[sensor] = stamp,temp
                values[sensor].append((stamp,temp))
    return values

def walking_times(db, graph, mapped, positions, now):
    from graph import distance
    by_sensor = {sensor:edge for edge,sensors in mapped.items() for sensor in sensors}
    def distances(sensor):
        edge=by_sensor[sensor]
        a,b,length=graph.edges[edge]
        point=positions[sensor][:2]
        origin,target=graph.nodes[a],graph.nodes[b]
        fraction=max(0,min(1,(distance(point,origin)**2+length**2-distance(point,target)**2)/(2*length**2)))
        return {a:length*fraction,b:length*(1-fraction)}
    projections={sensor:distances(sensor) for sensor in by_sensor}
    groups=defaultdict(list)
    for sender,sensor,stamp,rssi in db.execute("""SELECT sender,sensor,timestamp,rssi FROM reading
            WHERE mode='mobile' AND timestamp>=? AND timestamp<=? AND sender IS NOT NULL
            ORDER BY sender,timestamp DESC""",(now-86400,now)):
        if sender=="sensor":
            continue
        group=groups[sender]
        if group and group[-1][0]==sensor and group[-1][1]-stamp<60:
            if (rssi or -999)>(group[-1][2] or -999):
                group[-1]=(sensor,stamp,rssi)
        else:
            group.append((sensor,stamp,rssi))
    observations=defaultdict(list)
    for events in groups.values():
        for (later,end,_),(earlier,start,_) in zip(events,events[1:]):
            if earlier==later or not 0<end-start<=600 or not {earlier,later}<=by_sensor.keys():
                continue
            first,second=by_sensor[earlier],by_sensor[later]
            p,q=projections[earlier],projections[later]
            if first==second:
                node=graph.edges[first][0]
                span=abs(p[node]-q[node])
            else:
                junction=p.keys() & q.keys()
                if len(junction)!=1:
                    continue
                node=next(iter(junction))
                span=p[node]+q[node]
            if span<1:
                continue
            seconds_per_m=(end-start)/span
            for edge in {first,second}:
                length=graph.edges[edge][2]
                observations[edge].append((end,max(length/1.8,length*seconds_per_m)))
    result={}
    for edge,values in observations.items():
        latest=[v for _,v in sorted(values,reverse=True)[:20]]
        median=statistics.median(latest)
        result[edge]=statistics.median(v for v in latest if v<=3*median)
    return result

def refresh(graph):
    now = time.time()
    cfg = settings()
    models = load_models(cfg)
    with closing(database()) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS weather (timestamp REAL PRIMARY KEY, temp REAL NOT NULL)")
        db.execute("""CREATE TABLE IF NOT EXISTS segment_cost(edge TEXT PRIMARY KEY, payload TEXT NOT NULL)""")
        weather = db.execute("SELECT temp FROM weather WHERE timestamp<=? AND timestamp>? ORDER BY timestamp DESC LIMIT 1",
                             (now,now-7200)).fetchone()
        directly = datasets(db,now)
        sensor_rows = db.execute("""SELECT sensor,mode,timestamp,lat,lon,fresh
              FROM installation ORDER BY sensor,timestamp DESC,mode""").fetchall()
        reported_coordinates = defaultdict(set)
        for sensor,_,_,lat,lon,_ in sensor_rows:
            reported_coordinates[sensor].add((lat,lon))
        positions = {}
        mapped = defaultdict(list)
        for sensor, mode, stamp, lat, lon, fresh in sensor_rows:
            if sensor in positions:
                continue
            positions[sensor] = (lat,lon,stamp,fresh)
            if len(reported_coordinates[sensor]) != 1:
                log.warning("Conflicting installation coordinates for %s",sensor)
                continue
            edge = graph.nearest_edge((lat,lon))
            if edge:
                mapped[edge].append(sensor)
        walking = walking_times(db,graph,mapped,positions,now)
        db.execute("""CREATE TABLE IF NOT EXISTS processed_reading(
            sensor TEXT NOT NULL, timestamp REAL NOT NULL, temp REAL NOT NULL,
            data_type TEXT NOT NULL, model_version TEXT NOT NULL,
            PRIMARY KEY(sensor,timestamp,data_type,model_version)) WITHOUT ROWID""")
        # 1) 센서별 현재 온도: 30분 이내 실측(보정 모델이 있으면 보정값), 없으면 기상청 기온 + 센서 편차(추정).
        sensor_temps = {}
        for sensor in sorted({sensor for sensors in mapped.values() for sensor in sensors}):
            recent = directly.get(sensor,[])
            if recent and now-recent[-1][0]<=1800:
                updated = recent[-1][0]
                avg = statistics.mean(t for stamp,t in recent if stamp>=updated-300)
                model = models.get(sensor)
                corrected = None
                if model:
                    hour = int(updated//3600)*3600
                    hours = hourly_readings(db,hour-3600,updated+0.0001,sensor).get(sensor,{})
                    corrected = predict(model,feature_row(hours,hour))
                applied = corrected is not None
                if applied:
                    avg = corrected
                db.execute("""INSERT INTO processed_reading VALUES (?,?,?,?,?)
                    ON CONFLICT(sensor,timestamp,data_type,model_version)
                    DO UPDATE SET temp=excluded.temp""",
                           (sensor,updated,avg,"corrected" if applied else "measured",
                            model["version"] if applied else "moving-average-v1"))
                sensor_temps[sensor] = (avg,updated,"corrected" if applied else "measured")
            elif weather:
                value = offset(db,sensor,now)
                if value is not None:
                    sensor_temps[sensor] = (weather[0]+value,now,"estimated")
        # 2) 센서 영향 반경: 센서가 직접 붙은 간선이 아니어도 반경 안이면 거리 가중 평균(IDW)으로 온도를 퍼뜨립니다.
        #    기상청 기온을 반경 거리의 가중치(1/R²)로 함께 섞어, 반경 경계에서 값이 끊기지 않게 합니다.
        radius = cfg.get("sensor_radius_m",SENSOR_RADIUS_M)
        nearby = defaultdict(list)
        if radius > 0:
            for sensor in sensor_temps:
                for edge,gap in graph.edges_within(positions[sensor][:2],radius).items():
                    nearby[edge].append((sensor,gap))
        costs = {}
        for edge, (_,_,length) in graph.edges.items():
            own = [sensor_temps[s] for s in mapped[edge] if s in sensor_temps]
            fresh = [row for row in own if row[2]!="estimated"]
            if fresh:
                temp = statistics.mean(row[0] for row in fresh)
                kind = "corrected" if any(row[2]=="corrected" for row in fresh) else "measured"
                updated, basis = max(row[1] for row in fresh), "sensor"
            elif own:
                temp = statistics.mean(row[0] for row in own)
                kind, updated, basis = "estimated", now, "sensor"
            elif nearby[edge]:
                pairs = [(1/max(gap,10)**2, sensor_temps[s][0]) for s,gap in nearby[edge]]
                if weather:
                    pairs.append((1/radius**2, weather[0]))
                temp = sum(w*t for w,t in pairs)/sum(w for w,_ in pairs)
                kind, basis = "estimated", "nearby_sensor"
                updated = max(sensor_temps[s][1] for s,_ in nearby[edge])
            else:
                temp = weather[0] if weather else None
                kind, updated = "estimated", now
                basis = "weather" if weather else None
            low, cool, warm, high = cfg.get("comfort_thresholds",[0,5,28,33])
            level = ("uncomfortable" if temp is not None and (temp<=low or temp>=high)
                     else "caution" if temp is not None and (temp<cool or temp>warm)
                     else "comfortable" if temp is not None else None)
            multiplier, score = {"uncomfortable":(2.5,40),"caution":(1.5,67),
                                  "comfortable":(1,100),None:(1,None)}[level]
            walk = walking.get(edge,length/1.3)
            costs[edge] = dict(segment_id=edge,temperature=temp,data_type=kind,
                               updated_at=iso(updated),walking_time_sec=walk,
                               comfort_level=level,comfort_score=score,weight=walk*multiplier,
                               basis=basis)
        db.executemany("INSERT OR REPLACE INTO segment_cost VALUES (?,?)",
                       ((key,json.dumps(value)) for key,value in costs.items()))
    return costs,positions,mapped

def offset(db, sensor, now):
    # Match each observation to its containing KST hour, then weight hours equally.
    pairs = db.execute("""SELECT w.timestamp,avg(r.temp)-w.temp FROM reading r
        JOIN weather w ON w.timestamp=CAST(r.timestamp/3600 AS INTEGER)*3600
        WHERE r.sensor=? AND r.mode='direct' AND r.timestamp<? AND r.temp BETWEEN -40 AND 60
        AND NOT (r.sensor IN ('sensor 31','sensor 32') AND r.temp=0)
        GROUP BY w.timestamp""",(sensor,now)).fetchall()
    target = datetime.fromtimestamp(now,KST)
    matching = [(datetime.fromtimestamp(t,KST),v) for t,v in pairs]
    matching = [(dt,v) for dt,v in matching if dt.hour==target.hour and
                (dt.weekday()>=5)==(target.weekday()>=5)]
    if len({dt.date() for dt,_ in matching})>=5:
        return statistics.mean(v for _,v in matching)
    recent = [v for t,v in pairs if now-7*86400<=t]
    return statistics.median(recent) if recent else None

def sync(stop):
    api = PublicAPI()
    while not stop.is_set():
        try:
            with closing(database()) as db:
                api.latest(db)
                if api.key:
                    now = time.time()
                    for (sensor,) in db.execute("SELECT DISTINCT sensor FROM installation").fetchall():
                        if stop.is_set():
                            return
                        last = db.execute("SELECT synced_until FROM sync_state WHERE sensor=?",(sensor,)).fetchone()
                        start = max(now-7*86400,last[0]) if last else now-7*86400
                        if start<now:
                            api.history(db,sensor,start,now)
                            with db:
                                db.execute("INSERT OR REPLACE INTO sync_state VALUES (?,?)",(sensor,now))
        except Exception:
            log.exception("Sensor synchronization failed")
        stop.wait(300)

def costs_worker(app,stop):
    while not stop.is_set():
        started = time.monotonic()
        try:
            app.state.snapshot = refresh(app.state.graph)
        except Exception:
            log.exception("Could not refresh segment costs")
        stop.wait(max(0,60-time.monotonic()+started))

def daily_operations(app,stop,path):
    last_day = None
    while not stop.is_set():
        day = datetime.now(KST).date().isoformat()
        if day!=last_day:
            try:
                cfg = settings()
                with closing(database()) as db:
                    known = [s for (s,) in db.execute("SELECT DISTINCT sensor FROM reading")]
                    location = ROOT/cfg.get("backup_directory","data/backups")/day
                    backup(db,location/"campus.sqlite3")
                    if path.exists():
                        shutil.copyfile(path,location/"graph.json")
                    (location/"calibration.json").write_text(
                        json.dumps(load_models(cfg),indent=2),encoding="utf-8")
                for sensor in known:
                    for day_type in ("weekday","weekend"):
                        if stop.is_set():
                            return
                        app.state.trends[(sensor,day_type)]=trend_data(sensor,day_type)
                last_day=day
            except Exception:
                log.exception("Daily backup or trend calculation failed")
        stop.wait(3600)

@asynccontextmanager
async def lifecycle(app):
    cfg = settings()
    path = ROOT/cfg.get("graph","osm/gaesin-1km.json")
    stop = threading.Event()
    app.state.graph = Graph(json.loads(path.read_text(encoding="utf-8-sig"))) if path.exists() else None
    boundary = ROOT/cfg.get("boundary","osm/boundary.geojson")
    app.state.boundary = json.loads(boundary.read_text(encoding="utf-8-sig")) if boundary.exists() else None
    app.state.snapshot = None
    app.state.astar = False
    app.state.trends = {}
    if app.state.graph:
        app.state.snapshot = refresh(app.state.graph)
        weights = {k:v["weight"] for k,v in app.state.snapshot[0].items()}
        benchmark = app.state.graph.benchmark(weights)
        app.state.astar = benchmark["use_astar"]
        log.info("Routing comparison %s",benchmark)
        threading.Thread(target=costs_worker,args=(app,stop),daemon=True).start()
    if cfg.get("kma_api_key"):
        threading.Thread(target=sync_weather,args=(stop,cfg["kma_api_key"]),daemon=True).start()
    if cfg.get("daily_operations", True):
        threading.Thread(target=daily_operations,args=(app,stop,path),daemon=True).start()
    if cfg.get("sync",True) and cfg.get("sensor_api"):
        threading.Thread(target=sync,args=(stop,),daemon=True).start()
    try:
        yield
    finally:
        stop.set()

app = FastAPI(lifespan=lifecycle)

def ok(data, message="success"):
    return dict(status="OK",message=message,data=data)

@app.exception_handler(HTTPException)
async def http_error(request,error):
    return JSONResponse(dict(status="ERROR",message=error.detail,data=None),error.status_code)

@app.exception_handler(RequestValidationError)
async def invalid(request,error):
    return JSONResponse(dict(status="ERROR",message="요청 형식을 확인하세요.",data=None),422)

class Point(BaseModel):
    latitude: float = Field(ge=-90,le=90)
    longitude: float = Field(ge=-180,le=180)

class RouteRequest(BaseModel):
    start: Point
    destination: Point

@app.get("/health")
def health():
    return ok({"graph_ready":app.state.graph is not None})

@app.get("/api/v1/sensors/latest")
def latest():
    with closing(database()) as db:
        rows = db.execute("""SELECT i.sensor,i.lat,i.lon,i.timestamp,i.fresh,r.temp,r.co2,r.co2_type
          FROM installation i LEFT JOIN reading r ON i.sensor=r.sensor AND i.mode=r.mode
          AND i.timestamp=r.timestamp ORDER BY i.sensor,i.timestamp DESC,i.mode""")
        result = {}
        coordinates = defaultdict(set)
        now = time.time()
        for sensor,lat,lon,ts,fresh,temp,co2,kind in rows:
            coordinates[sensor].add((lat,lon))
            result.setdefault(sensor,dict(sensor_id=sensor,latitude=lat,longitude=lon,
               measured_at=iso(ts),fresh=bool(fresh and now-ts<3600),
               temperature=temp,co2=co2,co2_type=kind or "unknown",
               data_type="measured",updated_at=iso(ts),status="maintenance" if now-ts>=3600 else "active"))
        ambiguous = sorted(sensor for sensor,coords in coordinates.items() if len(coords)>1)
        return ok({"sensors":[record for sensor,record in result.items() if sensor not in ambiguous],
                   "coordinate_issues":ambiguous})

@app.get("/api/v1/sensors/{sensor}/trend")
def trend(sensor,day_type="weekday"):
    if day_type not in {"weekday","weekend"}:
        raise HTTPException(400,"요일 값을 확인하세요.")
    try:
        sensor = sensor_id(sensor)
    except ValueError as error:
        raise HTTPException(404,str(error))
    key = sensor,day_type
    if key not in app.state.trends:
        app.state.trends[key] = trend_data(sensor,day_type)
    return app.state.trends[key]

def trend_data(sensor,day_type):
    with closing(database()) as db:
        rows = db.execute("""SELECT timestamp,temp,co2,co2_type FROM reading
            WHERE sensor=? ORDER BY timestamp DESC, mode""",(sensor,))
        hours = defaultdict(lambda:([],[]))
        dates = set()
        gas_type = None
        for stamp,temp,co2,kind in rows:
            dt = datetime.fromtimestamp(stamp,KST)
            if (dt.weekday()>=5)!=(day_type=="weekend"):
                continue
            temps,co2s = hours[dt.hour]
            if temp is not None and -40<=temp<=60 and not (temp==0 and sensor in {"sensor 31","sensor 32"}):
                temps.append(temp)
                dates.add(dt.date())
            if co2 is not None and 400<=co2<=60000:
                if gas_type is None:
                    gas_type = kind
                if gas_type == kind:
                    co2s.append(co2)
                    dates.add(dt.date())
    valid = len(dates)>=5
    stats = [dict(hour=h,temperature_mean=statistics.mean(t) if t else None,
                  temperature_std=statistics.pstdev(t) if t else None,
                  co2_mean=statistics.mean(c) if c else None,co2_std=statistics.pstdev(c) if c else None,
                  sample_count=max(len(t),len(c))) for h,(t,c) in sorted(hours.items())] if valid else []
    return ok(dict(sensor_id=sensor,day_type=day_type,valid=valid,observed_days=len(dates),hours=stats,
                   co2_type=gas_type or co2_type(sensor)))

LEVEL_NAMES = {"comfortable":"쾌적","caution":"주의","uncomfortable":"불쾌"}

def same_route_reason(segments):
    """쾌적 경로가 최단 경로와 같을 때, 왜 같은지 사용자에게 알려 줄 문장."""
    if not any(s.get("basis") in ("sensor","nearby_sensor") for s in segments):
        if any(s["temperature"] is not None for s in segments):
            return "경로 주변에 센서 측정값이 없어 기상청 기온만으로 판단했습니다. 구간별 차이가 없어 최단 경로를 안내합니다."
        return "기온 정보가 없어 쾌적도를 비교할 수 없습니다. 최단 경로를 안내합니다."
    temps = [s["temperature"] for s in segments if s["temperature"] is not None]
    levels = {s["comfort_level"] for s in segments if s["comfort_level"]}
    if len(levels)==1:
        return (f"경로 주변 기온이 모두 '{LEVEL_NAMES[levels.pop()]}' 수준({min(temps):.1f}~{max(temps):.1f}℃)으로 비슷해 "
                "최단 경로가 가장 쾌적한 경로입니다.")
    return "주변에 더 쾌적한 우회 경로가 없어 최단 경로가 가장 쾌적한 경로입니다."

@app.post("/api/v1/routes/recommend")
def recommend(request: RouteRequest):
    graph,snapshot = app.state.graph,app.state.snapshot
    if not graph or not snapshot:
        raise HTTPException(503,"개신캠퍼스 보행 그래프와 구간 비용이 필요합니다.")
    costs,positions,mapped = snapshot
    cfg = settings()
    # 서비스 범위: 캠퍼스 중심 반경 1km. 외부에서 캠퍼스로 들어오는 경로도 안내합니다.
    center = tuple(cfg.get("service_center",SERVICE_CENTER))
    radius = cfg.get("service_radius_m",SERVICE_RADIUS_M)
    points = [(p.latitude,p.longitude) for p in (request.start,request.destination)]
    if any(distance(center,point)>radius for point in points):
        raise HTTPException(400,f"출발지와 도착지는 캠퍼스 반경 {radius/1000:g}km 안에서 선택해 주세요.")
    try:
        near = [graph.candidates(point) for point in points]
    except ValueError as error:
        raise HTTPException(400,str(error))
    if min(near[0],key=near[0].get)==min(near[1],key=near[1].get):
        raise HTTPException(400,"출발과 도착이 같은 보행로 정점입니다.")
    # 후보 정점까지 걷는 거리도 비용에 넣습니다: 최단은 m, 쾌적은 보행 시간(초, 1.3 m/s) 단위.
    lengths = {k:e[2] for k,e in graph.edges.items()}
    shortest = graph.route(near[0],near[1],lengths)
    if shortest is None:
        raise HTTPException(404,"OSM 보행로가 연결되어 있지 않습니다.")
    seconds = [{node:gap/1.3 for node,gap in candidates.items()} for candidates in near]
    comfort = graph.route(seconds[0],seconds[1],{key:value["weight"] for key,value in costs.items()},app.state.astar)
    def route(path,kind):
        nodes,edges,_,_ = path
        sensors = list(dict.fromkeys(
            sensor for node,edge in zip(nodes,edges)
            for sensor in sorted(mapped.get(edge,()), key=lambda name: distance(graph.nodes[node],positions[name][:2]))))
        # 앱이 sensor 01~34 전체를 BLE로 수집하므로 경로상 마지막 센서를 도착 센서로 사용합니다.
        arrival = sensors[-1] if sensors else None
        if arrival and distance(positions[arrival][:2], points[1]) > 50:
            arrival = None
        return dict(route_id=str(uuid4()),route_type=kind,distance_m=round(sum(lengths[e] for e in edges)),
                    estimated_time_sec=round(sum(costs[e]["walking_time_sec"] for e in edges)),
                    geometry=dict(type="LineString",coordinates=[list(reversed(graph.nodes[n])) for n in nodes]),
                    segment_ids=edges,sensor_ids=sensors,arrival_sensor_id=arrival,
                    segments=[costs[e] for e in edges])
    first,second = route(shortest,"shortest"),route(comfort,"comfortable")
    delta = second["estimated_time_sec"]-first["estimated_time_sec"]
    if shortest[1]==comfort[1] or delta>max(300,first["estimated_time_sec"]*.3):
        reason = (same_route_reason([costs[e] for e in shortest[1]]) if shortest[1]==comfort[1]
                  else "쾌적 경로의 추가 시간이 허용 범위를 초과합니다.")
        return ok(dict(routes=[first],comparison=None),reason)
    avoided = [e for e in shortest[1] if e not in comfort[1] and costs[e]["comfort_level"]=="uncomfortable"]
    return ok(dict(routes=[first,second],comparison=dict(additional_time_sec=delta,
        additional_distance_m=second["distance_m"]-first["distance_m"],
        avoided_uncomfortable_segments=len(avoided),avoided_segment_ids=avoided)))









