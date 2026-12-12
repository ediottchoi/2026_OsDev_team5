import csv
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

def eco2_observations(db, now, config):
    """Only explicitly identified eCO2; 30-minute freshness, 5-minute mean."""
    values = defaultdict(list)
    for sensor, mode, stamp, value, kind in db.execute(
            "SELECT sensor,mode,timestamp,co2,co2_type FROM reading "
            "WHERE timestamp>=? AND timestamp<=? ORDER BY timestamp",
            (now-1800, now)):
        if co2_type(sensor, mode, kind, config.get("co2_types", {})) != "eCO2":
            continue
        if value is not None and math.isfinite(value) and 400 <= value <= 60000:
            values[sensor].append((stamp, value))
    return {sensor: (statistics.mean(v for t,v in rows if t>=rows[-1][0]-300), rows[-1][0])
            for sensor,rows in values.items()}


def segment_eco2(a, b, sensors, positions, observed, now, radius):
    own = [sensor for sensor in sensors if sensor in observed]
    if own:
        return (statistics.mean(observed[s][0] for s in own),
                max(observed[s][1] for s in own), "sensor_measured", own)
    midpoint = ((a[0]+b[0])/2, (a[1]+b[1])/2)
    nearby = [(distance(midpoint, positions[s][:2]), s) for s in observed if s in positions]
    if nearby:
        gap, sensor = min(nearby)
        if gap <= radius:
            value, stamp = observed[sensor]
            return value, stamp, "neighbor_measured", [sensor]
    return None, None, "unavailable", []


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

def calibrated_observations(db, mapped, models, recent_readings):
    corrected = {}
    for sensor in sorted({sensor for sensors in mapped.values() for sensor in sensors if sensor in models}):
        recent = recent_readings.get(sensor)
        if not recent:
            continue
        updated = recent[-1][0]
        hour = int(updated//3600)*3600
        hours = hourly_readings(db,hour-3600,math.nextafter(updated,math.inf),sensor).get(sensor,{})
        model = models[sensor]
        temp = predict(model,feature_row(hours,hour))
        if temp is None or not math.isfinite(temp):
            continue
        corrected[sensor] = (temp,updated)
        db.execute("""INSERT INTO processed_reading VALUES (?,?,?,?,?)
            ON CONFLICT(sensor,timestamp,data_type,model_version)
            DO UPDATE SET temp=excluded.temp""",
            (sensor,updated,temp,"corrected",model["version"]))
    return corrected


def segment_temperature(a, b, sensors, positions, observed, calibrated, weather, now, radius):
    """observed: {센서: (기온, 측정 시각)} — 보정값과 실측 이동평균을 합친 것, calibrated: 보정값을 쓴 센서."""
    own = [sensor for sensor in sensors if sensor in observed]
    if own:
        temp = statistics.mean(observed[sensor][0] for sensor in own)
        updated = max(observed[sensor][1] for sensor in own)
        if any(sensor in calibrated for sensor in own):
            return temp, updated, "corrected", "sensor_calibrated", own
        return temp, updated, "measured", "sensor_measured", own

    midpoint = ((a[0]+b[0])/2, (a[1]+b[1])/2)
    nearby = [(distance(midpoint,positions[sensor][:2]),sensor) for sensor in observed]
    if nearby:
        gap, sensor = min(nearby)
        if gap<=radius:
            temp,updated = observed[sensor]
            source = "neighbor_calibrated" if sensor in calibrated else "neighbor_measured"
            return temp, updated, "estimated", source, [sensor]
    if weather:
        return weather[0], weather[1], "estimated", "asos", []
    return None, now, "estimated", "unavailable", []


def read_scenarios(config):
    path = ROOT/config.get("scenario_csv","data/scenarios.csv")
    if not path.exists():
        return {}
    scenarios = {}
    with path.open(encoding="utf-8-sig",newline="") as file:
        rows = csv.DictReader(file)
        if not {"scenario_id","sensor_id","temperature_c"} <= set(rows.fieldnames or []):
            raise ValueError("CSV 열 이름은 scenario_id,sensor_id,temperature_c가 필요합니다.")
        for row in rows:
            try:
                name = (row["scenario_id"] or "").strip()
                if not name or len(name)>80:
                    raise ValueError("시나리오 이름을 확인하세요.")
                raw_sensor = (row["sensor_id"] or "").strip()
                sensor = sensor_id(raw_sensor) if raw_sensor else None
                temp = float(row["temperature_c"] or "")
                if not -40<=temp<=60:
                    raise ValueError("온도 범위는 -40~60℃입니다.")
                values = scenarios.setdefault(name,{})
                if sensor in values:
                    raise ValueError("같은 시나리오에 동일한 센서 또는 기본값이 중복됐습니다.")
                raw_eco2 = (row.get("eco2_ppm") or "").strip()
                eco2 = float(raw_eco2) if raw_eco2 else None
                if eco2 is not None and not 400 <= eco2 <= 60000:
                    raise ValueError("eCO2 범위는 400~60000ppm입니다.")
                values[sensor] = (temp, eco2)
            except ValueError as error:
                raise ValueError(f"시나리오 CSV {rows.line_num}행: {error}") from error
    return scenarios


def scenario_costs(name, config, live_costs, mapped, graph, positions):
    try:
        values = read_scenarios(config).get(name)
    except (ValueError,OSError) as error:
        raise HTTPException(422,str(error) if isinstance(error,ValueError) else "시나리오 CSV를 읽을 수 없습니다.") from error
    if values is None:
        raise HTTPException(404,"선택한 시나리오가 없습니다.")
    configured = set(values)-{None}
    connected = configured & {sensor for sensors in mapped.values() for sensor in sensors}
    if configured and not connected:
        raise HTTPException(422,"시나리오 센서가 보행로에 연결되지 않았습니다. 센서 좌표와 audit 결과를 확인하세요.")
    # 실시간 모드와 같이, 센서가 직접 붙지 않은 구간도 반경 안의 가장 가까운 시나리오 센서 값을 씁니다.
    radius = config.get("neighbor_temperature_radius_m",50)
    costs = {}
    for edge, original in live_costs.items():
        ids = [sensor for sensor in mapped.get(edge,()) if sensor in connected]
        source = "scenario_sensor"
        if not ids and connected:
            a,b,_ = graph.edges[edge]
            midpoint = ((graph.nodes[a][0]+graph.nodes[b][0])/2,(graph.nodes[a][1]+graph.nodes[b][1])/2)
            gap,sensor = min((distance(midpoint,positions[sensor][:2]),sensor) for sensor in connected)
            if gap<=radius:
                ids,source = [sensor],"scenario_neighbor"
        temp = statistics.mean(values[sensor][0] for sensor in ids) if ids else values.get(None, (None,None))[0]
        # Resolve eCO2 independently: a temperature-only row must not hide a gas default.
        gas_ids = [sensor for sensor in mapped.get(edge,()) if sensor in connected and values[sensor][1] is not None]
        gas_source = "scenario_sensor"
        gas_candidates = [sensor for sensor in connected if values[sensor][1] is not None]
        if not gas_ids and gas_candidates:
            a,b,_ = graph.edges[edge]
            midpoint = ((graph.nodes[a][0]+graph.nodes[b][0])/2,(graph.nodes[a][1]+graph.nodes[b][1])/2)
            gap,sensor = min((distance(midpoint,positions[sensor][:2]),sensor) for sensor in gas_candidates)
            if gap<=config.get("neighbor_eco2_radius_m",50):
                gas_ids,gas_source = [sensor],"scenario_neighbor"
        eco2 = statistics.mean(values[sensor][1] for sensor in gas_ids) if gas_ids else values.get(None,(None,None))[1]
        fields = comfort_fields(temp,eco2,config)
        costs[edge] = dict(original,temperature=temp,data_type="estimated",
                           temperature_source=source if ids else "scenario_default" if temp is not None else "unavailable",
                           temperature_sensor_ids=ids,eco2_ppm=eco2,
                           eco2_source=gas_source if gas_ids else "scenario_default" if eco2 is not None else "unavailable",
                           eco2_sensor_ids=gas_ids,eco2_updated_at=None,
                           **fields,weight=original["walking_time_sec"]*fields["comfort_multiplier"])
    return costs,dict(id=name,mapped_sensors=sorted(connected),unmapped_sensors=sorted(configured-connected))

def temperature_grade(temp,cfg):
    low, cool, warm, high = cfg.get("comfort_thresholds",[0,5,28,33])
    level = ("uncomfortable" if temp is not None and (temp<=low or temp>=high)
             else "caution" if temp is not None and (temp<cool or temp>warm)
             else "comfortable" if temp is not None else None)
    multiplier, score = {"uncomfortable":(2.5,40),"caution":(1.5,67),
                          "comfortable":(1,100),None:(1,None)}[level]
    return level,multiplier,score


def comfort_fields(temp, eco2, cfg):
    temperature_level, temperature_multiplier, _ = temperature_grade(temp,cfg)
    caution, high = cfg.get("eco2_thresholds", [1000,2000])
    if not (math.isfinite(caution) and math.isfinite(high) and 400 <= caution < high <= 60000):
        raise ValueError("eco2_thresholds must satisfy 400 <= caution < high <= 60000")
    eco2_level = (None if eco2 is None else "uncomfortable" if eco2>=high
                 else "caution" if eco2>=caution else "comfortable")
    gas_multiplier = {None:1,"comfortable":1,"caution":1.5,"uncomfortable":2.5}[eco2_level]
    multiplier = temperature_multiplier + gas_multiplier - 1
    levels = [level for level in (temperature_level,eco2_level) if level is not None]
    level = max(levels,key={"comfortable":0,"caution":1,"uncomfortable":2}.get) if levels else None
    return dict(temperature_level=temperature_level,eco2_level=eco2_level,
                temperature_multiplier=temperature_multiplier,eco2_multiplier=gas_multiplier,
                comfort_multiplier=multiplier,comfort_level=level,
                comfort_score=round(100/multiplier) if levels else None)


def refresh(graph):
    now = time.time()
    cfg = settings()
    models = load_models(cfg)
    with closing(database()) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS weather (timestamp REAL PRIMARY KEY, temp REAL NOT NULL)")
        db.execute("""CREATE TABLE IF NOT EXISTS segment_cost(edge TEXT PRIMARY KEY, payload TEXT NOT NULL)""")
        weather = db.execute("SELECT temp,timestamp FROM weather WHERE timestamp<=? AND timestamp>? ORDER BY timestamp DESC LIMIT 1",
                             (now,now-7200)).fetchone()
        recent = datasets(db,now)
        gas_observed = eco2_observations(db,now,cfg)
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
        fresh = {sensor:rows for sensor,rows in recent.items() if now-rows[-1][0]<=1800}
        corrected = calibrated_observations(db,mapped,models,fresh)
        # 보정 모델이나 과거 조회 기록이 없는 센서는 최근 5분 실측 평균을 그대로 씁니다.
        observed = dict(corrected)
        for sensor in {sensor for sensors in mapped.values() for sensor in sensors}-corrected.keys():
            rows = fresh.get(sensor)
            if not rows:
                continue
            updated = rows[-1][0]
            temp = statistics.mean(value for stamp,value in rows if stamp>=updated-300)
            observed[sensor] = (temp,updated)
            db.execute("""INSERT INTO processed_reading VALUES (?,?,?,?,?)
                ON CONFLICT(sensor,timestamp,data_type,model_version)
                DO UPDATE SET temp=excluded.temp""",
                (sensor,updated,temp,"measured","moving-average-v1"))
        gas_observed = {s:v for s,v in gas_observed.items() if any(s in ids for ids in mapped.values())}
        radius = cfg.get("neighbor_temperature_radius_m",50)
        costs = {}
        for edge, (a,b,length) in graph.edges.items():
            temp, updated, kind, source, source_sensors = segment_temperature(
                graph.nodes[a],graph.nodes[b],mapped.get(edge,()),positions,observed,corrected,weather,now,radius)
            eco2,gas_stamp,gas_source,gas_sensors = segment_eco2(
                graph.nodes[a],graph.nodes[b],mapped.get(edge,()),positions,gas_observed,now,
                cfg.get("neighbor_eco2_radius_m",50))
            fields = comfort_fields(temp,eco2,cfg)
            walk = walking.get(edge,length/1.3)
            costs[edge] = dict(segment_id=edge,temperature=temp,data_type=kind,
                               updated_at=iso(updated),walking_time_sec=walk,
                               temperature_source=source,temperature_sensor_ids=source_sensors,
                               eco2_ppm=eco2,eco2_source=gas_source,eco2_sensor_ids=gas_sensors,
                               eco2_updated_at=iso(gas_stamp) if gas_stamp is not None else None,
                               **fields,weight=walk*fields["comfort_multiplier"])
        db.executemany("INSERT OR REPLACE INTO segment_cost VALUES (?,?)",
                       ((key,json.dumps(value)) for key,value in costs.items()))
    return costs,positions,mapped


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
    scenario_id: str | None = Field(default=None,min_length=1,max_length=80)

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

@app.get("/api/v1/scenarios")
def list_scenarios():
    try:
        return ok({"scenarios":sorted(read_scenarios(settings()))})
    except (ValueError,OSError) as error:
        raise HTTPException(422,str(error) if isinstance(error,ValueError) else "시나리오 CSV를 읽을 수 없습니다.") from error


@app.post("/api/v1/routes/recommend")
def recommend(request: RouteRequest):
    graph,snapshot = app.state.graph,app.state.snapshot
    if not graph or not snapshot:
        raise HTTPException(503,"개신캠퍼스 보행 그래프와 구간 비용이 필요합니다.")
    costs,positions,mapped = snapshot
    cfg = settings()
    scenario = None
    if request.scenario_id is not None:
        costs,scenario = scenario_costs(request.scenario_id,cfg,costs,mapped,graph,positions)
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
        reason = "두 경로가 같습니다." if shortest[1]==comfort[1] else "쾌적 경로의 추가 시간이 허용 범위를 초과합니다."
        return ok(dict(routes=[first],comparison=None,scenario=scenario),reason)
    avoided = [e for e in shortest[1] if e not in comfort[1] and costs[e]["comfort_level"]=="uncomfortable"]
    return ok(dict(routes=[first,second],scenario=scenario,comparison=dict(additional_time_sec=delta,
        additional_distance_m=second["distance_m"]-first["distance_m"],
        avoided_uncomfortable_segments=len(avoided),avoided_segment_ids=avoided)))











