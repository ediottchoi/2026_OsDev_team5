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
from typing import Literal

from fastapi import FastAPI, HTTPException
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from graph import Graph, distance
from analysis_tools import backup
from calibration import feature_row, hourly_readings, load_models, predict
from weather import sync_weather
from shade import shade_fractions, shade_multiplier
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


def segment_temperature(a, b, sensors, positions, corrected, weather, now, radius):
    own = [sensor for sensor in sensors if sensor in corrected]
    if own:
        temp = statistics.mean(corrected[sensor][0] for sensor in own)
        updated = max(corrected[sensor][1] for sensor in own)
        return temp, updated, "corrected", "sensor_calibrated", own

    midpoint = ((a[0]+b[0])/2, (a[1]+b[1])/2)
    nearby = [(distance(midpoint,positions[sensor][:2]),sensor) for sensor in corrected]
    if nearby:
        gap, sensor = min(nearby)
        if gap<=radius:
            temp,updated = corrected[sensor]
            return temp, updated, "estimated", "neighbor_calibrated", [sensor]
    if weather:
        return weather[0], weather[1], "estimated", "asos", []
    return None, now, "estimated", "unavailable", []


def read_scenarios(config, with_sun_times=False):
    """{시나리오: {센서 또는 None(기본값): (기온, eCO2 또는 None)}}.
    with_sun_times면 {시나리오: 그림자 계산 시각}도 함께 돌려줍니다.
    선택 열: eco2_ppm(가상 eCO2, 400~60000), sun_time(그림자 계산 시각)."""
    path = ROOT/config.get("scenario_csv","data/scenarios.csv")
    scenarios, sun_times = {}, {}
    if not path.exists():
        return (scenarios,sun_times) if with_sun_times else scenarios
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
                values[sensor] = (temp,eco2)
                # 선택 열 sun_time: 이 시각의 해 위치로 그림자를 계산 (예: 2026-07-20T14:00, 한국 시간)
                raw_time = (row.get("sun_time") or "").strip()
                if raw_time:
                    moment = datetime.fromisoformat(raw_time)
                    stamp = (moment if moment.tzinfo else moment.replace(tzinfo=KST)).timestamp()
                    if sun_times.get(name,stamp)!=stamp:
                        raise ValueError("같은 시나리오에 sun_time이 서로 다르게 적혀 있습니다.")
                    sun_times[name] = stamp
            except ValueError as error:
                raise ValueError(f"시나리오 CSV {rows.line_num}행: {error}") from error
    return (scenarios,sun_times) if with_sun_times else scenarios


def scenario_costs(name, config, live_costs, mapped, graph, positions):
    try:
        scenarios,sun_times = read_scenarios(config,with_sun_times=True)
        values = scenarios.get(name)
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
    sun_time = sun_times.get(name)
    shade = None
    if sun_time is not None:
        try:
            shade = shade_fractions(graph,sun_time,config) or {}
        except Exception:
            log.exception("Could not compute scenario shade")
    gas_candidates = [sensor for sensor in connected if values[sensor][1] is not None]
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
        temp = statistics.mean(values[sensor][0] for sensor in ids) if ids else values.get(None,(None,None))[0]
        # 가상 eCO2도 기온과 같은 방식: 직접 붙은 센서 → 반경 안 가장 가까운 센서 → 시나리오 기본값.
        gas_ids = [sensor for sensor in mapped.get(edge,()) if sensor in connected and values[sensor][1] is not None]
        gas_source = "scenario_sensor"
        if not gas_ids and gas_candidates:
            a,b,_ = graph.edges[edge]
            midpoint = ((graph.nodes[a][0]+graph.nodes[b][0])/2,(graph.nodes[a][1]+graph.nodes[b][1])/2)
            gap,sensor = min((distance(midpoint,positions[sensor][:2]),sensor) for sensor in gas_candidates)
            if gap<=config.get("neighbor_eco2_radius_m",50):
                gas_ids,gas_source = [sensor],"scenario_neighbor"
        eco2 = statistics.mean(values[sensor][1] for sensor in gas_ids) if gas_ids else values.get(None,(None,None))[1]
        eco2_level,eco2_penalty = scenario_eco2_grade(eco2,config)
        level,multiplier,score = temperature_grade(temp,config)
        fraction = original.get("shade_fraction") if shade is None else shade.get(edge)
        extra,preference = shade_multiplier(fraction,temp,config)
        costs[edge] = dict(original,temperature=temp,data_type="estimated",
                           temperature_source=source if ids else "scenario_default" if temp is not None else "unavailable",
                           temperature_sensor_ids=ids,comfort_level=level,comfort_score=score,
                           co2_ppm=None,co2_penalty=0.0,co2_sensor_ids=[],
                           eco2_ppm=eco2,eco2_penalty=eco2_penalty,eco2_level=eco2_level,eco2_sensor_ids=gas_ids,
                           eco2_source=gas_source if gas_ids else "scenario_default" if eco2 is not None else "unavailable",
                           shade_fraction=fraction,shade_preference=preference,
                           comfort_multiplier=multiplier,shade_multiplier=round(extra,3),
                           temperature_weight=original["walking_time_sec"]*multiplier*extra,
                           weight=original["walking_time_sec"]*(multiplier*extra+eco2_penalty))
    return costs,dict(id=name,mapped_sensors=sorted(connected),unmapped_sensors=sorted(configured-connected),
                      sun_time=iso(sun_time) if sun_time is not None else None,
                      gas_type="eCO2" if any(v[1] is not None for v in values.values()) else None)

def scenario_eco2_grade(ppm,config):
    """가상 eCO2 경로 벌점. 실시간 CO2 모델(co2_cost)과는 별개입니다."""
    caution,high = config.get("scenario_eco2_thresholds",[1000,2000])
    if not (math.isfinite(caution) and math.isfinite(high) and 400<=caution<high<=60000):
        raise ValueError("Invalid scenario_eco2_thresholds")
    if ppm is None:
        return None,0.0
    if ppm>=high:
        return "uncomfortable",1.5
    if ppm>=caution:
        return "caution",0.5
    return "comfortable",0.0

def temperature_grade(temp,cfg):
    if temp is None:
        return None,1.0,None
    low, cool, warm, high = cfg.get("comfort_thresholds",[0,5,28,33])
    level = ("uncomfortable" if temp<=low or temp>=high
             else "caution" if temp<cool or temp>warm else "comfortable")

    preferred = float(cfg.get("preferred_temperature_c",15))
    if not math.isfinite(preferred):
        raise ValueError("preferred_temperature_c must be finite")
    deviation = max(0.0,abs(temp-preferred)-2.0)
    # 편차 1℃당 SLOPE씩 늘다가, 직선 구간(LINEAR_MAX)을 넘으면 증가폭이 줄며 최대 배수 CAP에 가까워집니다.
    SLOPE, CAP = 0.2, 4.0
    LINEAR_MAX = 0.75*(CAP-1)/SLOPE      # 11.25℃ → 배수 3.25
    room = CAP-1-SLOPE*LINEAR_MAX        # 꼬리 구간에서 더 늘 수 있는 양
    linear = min(deviation,LINEAR_MAX)
    # 전환점에서 기울기가 이어지도록 한 뒤 CAP에 점근합니다.
    tail = -room*math.expm1(-SLOPE*max(0.0,deviation-linear)/room)
    multiplier = 1.0+SLOPE*linear+tail
    return level,multiplier,round(100/multiplier)


def recent_co2(db, now, config):
    samples = defaultdict(lambda: defaultdict(list))
    configured = config.get("co2_types", {})
    upper = min(60000.0,float(config.get("route_co2_upper_exclusive_ppm",5000)))
    rows = db.execute("""SELECT sensor,mode,timestamp,co2,co2_type FROM reading
        WHERE timestamp BETWEEN ? AND ? AND co2>=400 AND co2<?""",
        (now-300,now,upper))
    for sensor,mode,stamp,value,declared in rows:
        if co2_type(sensor,mode,declared,configured) == "CO2":
            samples[sensor][stamp].append(value)
    return {sensor:statistics.median(statistics.median(values) for values in by_time.values())
            for sensor,by_time in samples.items() if len(by_time)>=3}

def co2_cost(sensors, observations, config):
    ids = sorted(sensor for sensor in sensors if sensor in observations)
    if not ids:
        return None,0.0,ids
    ppm = statistics.median(observations[sensor] for sensor in ids)
    reference = float(config.get("route_co2_reference_ppm",400))
    limit = max(0.0,float(config.get("route_co2_max_penalty",0.25)))
    # Route tuning only: scale over the next 1000 ppm and bound the influence.
    penalty = limit * min(1.0,max(0.0,(ppm-reference)/1000))
    return ppm,penalty,ids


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
        radius = cfg.get("neighbor_temperature_radius_m",50)
        gas = recent_co2(db,now,cfg)
        # 건물 그림자: 더우면 그늘, 추우면 햇볕 쪽 구간을 선호하도록 온도 비용에 배수를 더 곱합니다(10분마다 다시 계산).
        # CO2 벌점은 그늘과 상관없이 그대로 더합니다.
        try:
            shade = shade_fractions(graph,now,cfg)
        except Exception:
            log.exception("Could not compute building shade")
            shade = None
        costs = {}
        for edge, (a,b,length) in graph.edges.items():
            temp, updated, kind, source, source_sensors = segment_temperature(
                graph.nodes[a],graph.nodes[b],mapped.get(edge,()),positions,corrected,weather,now,radius)
            level,multiplier,score = temperature_grade(temp,cfg)
            walk = walking.get(edge,length/1.3)
            ppm,co2_penalty,co2_sensors = co2_cost(mapped.get(edge,()),gas,cfg)
            fraction = shade.get(edge) if shade else None
            extra,preference = shade_multiplier(fraction,temp,cfg)
            costs[edge] = dict(segment_id=edge,temperature=temp,data_type=kind,
                               updated_at=iso(updated),walking_time_sec=walk,
                               temperature_source=source,temperature_sensor_ids=source_sensors,
                               comfort_level=level,comfort_score=score,
                               co2_ppm=ppm,co2_penalty=co2_penalty,co2_sensor_ids=co2_sensors,
                               shade_fraction=fraction,shade_preference=preference,
                               comfort_multiplier=multiplier,shade_multiplier=round(extra,3),
                               temperature_weight=walk*multiplier*extra,weight=walk*(multiplier*extra+co2_penalty))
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
    route_mode: Literal["shortest","temperature","temperature_co2"] = "temperature"
    # 그늘 선호 강도(1이면 그늘 무시). 비우면 설정값(sun_factor, shadow_factor)을 씁니다.
    shade_factor: float | None = Field(default=None,ge=1,le=4)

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

def demo_route(cfg):
    """앱의 "데모 출발·도착 적용" 버튼 좌표. 설정에 없으면 settings.demo.json 값을 씁니다.
    (환경 변수 없이 평소 설정으로 켠 서버에서도 데모 시나리오를 바로 쓸 수 있게 합니다.)"""
    if cfg.get("demo_route"):
        return cfg["demo_route"]
    try:
        return json.loads((ROOT/"settings.demo.json").read_text(encoding="utf-8-sig")).get("demo_route")
    except (OSError,ValueError):
        return None

@app.get("/api/v1/scenarios")
def list_scenarios():
    try:
        cfg = settings()
        return ok({"scenarios":sorted(read_scenarios(cfg)),"demo_route":demo_route(cfg)})
    except (ValueError,OSError) as error:
        raise HTTPException(422,str(error) if isinstance(error,ValueError) else "시나리오 CSV를 읽을 수 없습니다.") from error


SENSOR_SOURCES = ("sensor_","neighbor_","scenario_sensor","scenario_neighbor")

def same_route_reason(segments):
    """쾌적 경로가 최단 경로와 같을 때, 왜 같은지 사용자에게 알려 줄 문장."""
    temps = [s["temperature"] for s in segments if s["temperature"] is not None]
    if not temps:
        return "기온 정보가 없어 쾌적도를 비교할 수 없습니다. 최단 경로를 안내합니다."
    if not any((s.get("temperature_source") or "").startswith(SENSOR_SOURCES) for s in segments):
        basis = ("시나리오 기본 기온" if any(s.get("temperature_source")=="scenario_default" for s in segments)
                 else "기상청 기온")
        return f"경로 주변에 센서 값이 없어 {basis}만으로 판단했습니다. 구간별 차이가 없어 최단 경로를 안내합니다."
    return "현재 경로 기준으로 비교한 결과, 최단 경로와 쾌적 경로가 같습니다."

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
        if request.route_mode == "temperature_co2":
            # 온도+CO2 모드에서는 구간 등급을 기온·eCO2 중 나쁜 쪽으로, 점수는 실제 가중치 기준으로 표시합니다.
            ranks = {None:-1,"comfortable":0,"caution":1,"uncomfortable":2}
            for value in costs.values():
                value["comfort_level"] = max((value["comfort_level"],value["eco2_level"]),key=ranks.get)
                if value["comfort_level"] is not None:
                    value["comfort_score"] = round(100*value["walking_time_sec"]/value["weight"])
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
    def route(path,kind):
        nodes,edges,_,_ = path
        sensors = list(dict.fromkeys(
            sensor for node,edge in zip(nodes,edges)
            for sensor in sorted(mapped.get(edge,()), key=lambda name: distance(graph.nodes[node],positions[name][:2]))))
        # 앱이 sensor 01~34 전체를 BLE로 수집하므로 경로상 마지막 센서를 도착 센서로 사용합니다.
        arrival = sensors[-1] if sensors else None
        if arrival and distance(positions[arrival][:2], points[1]) > 50:
            arrival = None
        return dict(route_id=str(uuid4()),route_type=kind,
                    route_mode="shortest" if kind=="shortest" else request.route_mode,distance_m=round(sum(lengths[e] for e in edges)),
                    estimated_time_sec=round(sum(costs[e]["walking_time_sec"] for e in edges)),
                    geometry=dict(type="LineString",coordinates=[list(reversed(graph.nodes[n])) for n in nodes]),
                    shaded_distance_m=round(sum(lengths[e]*(costs[e].get("shade_fraction") or 0) for e in edges)),
                    segment_ids=edges,sensor_ids=sensors,arrival_sensor_id=arrival,
                    segments=[costs[e] for e in edges])
    first = route(shortest,"shortest")
    result = dict(routes=[first],comparison=None,scenario=scenario,route_mode=request.route_mode)
    if request.route_mode=="shortest":
        return ok(result)
    seconds = [{node:gap/1.3 for node,gap in candidates.items()} for candidates in near]
    weight_key = "weight" if request.route_mode=="temperature_co2" else "temperature_weight"
    if request.shade_factor is None:
        weights = {key:value[weight_key] for key,value in costs.items()}
    else:
        weights = {key:value["walking_time_sec"]*(value.get("comfort_multiplier",1)
                   *shade_multiplier(value.get("shade_fraction"),value["temperature"],cfg,request.shade_factor)[0]
                   +(value.get("co2_penalty",0)+value.get("eco2_penalty",0)
                     if request.route_mode=="temperature_co2" else 0))
                   for key,value in costs.items()}
    comfort = graph.route(seconds[0],seconds[1],weights,app.state.astar)
    second = route(comfort,"comfortable")
    delta = second["estimated_time_sec"]-first["estimated_time_sec"]
    # 온도 기준에서는 최단·쾌적 경로를 항상 함께 돌려줍니다. 둘이 같거나 쾌적 경로가 너무 오래 걸리면
    # message에 이유를 담고, comparison.recommended로 먼저 보여 줄 경로를 알려 줍니다.
    same = shortest[1]==comfort[1]
    within = delta<=max(300,first["estimated_time_sec"]*.3)
    reason = (same_route_reason([costs[e] for e in shortest[1]]) if same
              else "success" if within else "쾌적 경로의 추가 시간이 허용 범위를 초과합니다.")
    avoided = [e for e in shortest[1] if e not in comfort[1] and costs[e]["comfort_level"]=="uncomfortable"]
    return ok(dict(result,routes=[first,second],comparison=dict(additional_time_sec=delta,
        additional_distance_m=second["distance_m"]-first["distance_m"],
        avoided_uncomfortable_segments=len(avoided),avoided_segment_ids=avoided,
        same_route=same,within_time_limit=within,recommended="comfortable" if within else "shortest")),reason)
















