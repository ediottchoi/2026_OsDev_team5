import argparse
import csv
import json
import logging
import math
import re
import sqlite3
import time
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

KST = timezone(timedelta(hours=9))
ROOT = Path(__file__).resolve().parent
LOG = logging.getLogger(__name__)
MOBILE_ECO2_SENSORS = frozenset({"sensor 07", "sensor 15", "sensor 31", "sensor 32", "sensor 33"})

def co2_type(sensor, mode=None, declared=None, configured=None):
    if declared in ("CO2", "eCO2"):
        return declared
    if mode == "mobile" and sensor in MOBILE_ECO2_SENSORS:
        return "eCO2"
    configured = configured if configured is not None else settings().get("co2_types", {})
    value = configured.get(sensor, "unknown")
    return value if value in ("CO2", "eCO2") else "unknown"

def settings():
    path = ROOT / "settings.local.json"
    return json.loads(path.read_text(encoding="utf-8-sig")) if path.exists() else {}

def database():
    config = settings()
    path = ROOT / config.get("database", "data/campus.sqlite3")
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, timeout=30)
    db.execute("PRAGMA journal_mode=WAL")
    db.executescript("""
        CREATE TABLE IF NOT EXISTS reading (
            sensor TEXT NOT NULL, mode TEXT NOT NULL, timestamp REAL NOT NULL,
            temp REAL, co2 INTEGER, sender TEXT, rssi INTEGER,
            source TEXT NOT NULL, co2_type TEXT NOT NULL DEFAULT 'unknown',
            PRIMARY KEY(sensor,mode,timestamp)
        ) WITHOUT ROWID;
        CREATE INDEX IF NOT EXISTS reading_timestamp ON reading(timestamp);
        CREATE TABLE IF NOT EXISTS installation (
            sensor TEXT NOT NULL, mode TEXT NOT NULL, timestamp REAL NOT NULL,
            lat REAL NOT NULL, lon REAL NOT NULL, fresh INTEGER NOT NULL,
            PRIMARY KEY(sensor,mode)
        ) WITHOUT ROWID;
        CREATE TABLE IF NOT EXISTS current_sensor_temperature (
            sensor TEXT PRIMARY KEY, timestamp REAL NOT NULL, temp REAL NOT NULL, data_type TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS sync_state (
            sensor TEXT PRIMARY KEY, synced_until REAL NOT NULL
        ) WITHOUT ROWID;
    """)
    if "co2_type" not in {row[1] for row in db.execute("PRAGMA table_info(reading)")}:
        with db:
            db.execute("BEGIN IMMEDIATE")
            if "co2_type" not in {row[1] for row in db.execute("PRAGMA table_info(reading)")}:
                db.execute("ALTER TABLE reading ADD COLUMN co2_type TEXT NOT NULL DEFAULT 'unknown'")
                for sensor, mode in db.execute("SELECT DISTINCT sensor, mode FROM reading").fetchall():
                    value = co2_type(sensor, mode, configured=config.get("co2_types", {}))
                    if value != "unknown":
                        db.execute("UPDATE reading SET co2_type=? WHERE sensor=? AND mode=?", (value, sensor, mode))
    return db

def sensor_id(raw):
    match = re.fullmatch(r"sensor\s*(\d{1,2})", raw.strip(), re.I)
    if not match or not 1 <= int(match[1]) <= 34:
        raise ValueError("Unknown campus sensor")
    return f"sensor {int(match[1]):02d}"

def date_time(value):
    try:
        result = float(value)
    except ValueError:
        parsed = datetime.fromisoformat(value)
        result = (parsed if parsed.tzinfo else parsed.replace(tzinfo=KST)).timestamp()
    if not math.isfinite(result):
        raise ValueError("Invalid timestamp")
    return result

def optional(value, cast):
    if value in ("", None):
        return None
    result = cast(value)
    if not math.isfinite(result):
        raise ValueError("Invalid numeric value")
    return result

def row_values(row, source, configured=None):
    sensor = sensor_id(row["sensor"])
    sender = row.get("sender") or None
    mode = row.get("mode")
    if not mode:
        if not sender:
            raise ValueError("Missing mode and sender")
        mode = "direct" if sender == "sensor" else "mobile"
    if mode not in ("mobile", "direct"):
        raise ValueError("Invalid mode")
    return (sensor, mode, date_time(row.get("timestamp") or row["time"]),
            optional(row.get("temp"), float), optional(row.get("co2"), int),
            sender, optional(row.get("rssi"), int), source,
            co2_type(sensor, mode, row.get("co2_type"), configured))

UPSERT = """INSERT INTO reading(sensor,mode,timestamp,temp,co2,sender,rssi,source,co2_type)
VALUES (?,?,?,?,?,?,?,?,?)
ON CONFLICT(sensor,mode,timestamp) DO UPDATE SET
temp=excluded.temp, co2=excluded.co2, sender=excluded.sender,
rssi=excluded.rssi, source=excluded.source,
co2_type=CASE WHEN excluded.co2_type='unknown' THEN reading.co2_type ELSE excluded.co2_type END
WHERE reading.source='latest' AND excluded.source!='latest'"""

def import_csv(db, path):
    accepted = 0
    configured = settings().get("co2_types", {})
    with open(path, encoding="utf-8-sig", newline="") as file, db:
        rows = csv.DictReader(file)
        if not {"sensor", "temp", "co2"} <= set(rows.fieldnames or []) or not (
            {"timestamp", "time"} & set(rows.fieldnames or [])
        ):
            raise ValueError("Unsupported sensor CSV header")
        batch = []
        before = db.total_changes
        for row in rows:
            try:
                batch.append(row_values(row, "csv", configured))
            except (KeyError, ValueError, TypeError) as error:
                raise ValueError(f"CSV line {rows.line_num}: {error}") from error
            accepted += 1
            if len(batch) == 5000:
                db.executemany(UPSERT, batch)
                batch.clear()
        db.executemany(UPSERT, batch)
    print(f"Rows read {accepted}, inserted or upgraded {db.total_changes - before}")

class PublicAPI:
    def __init__(self):
        config = settings()
        self.base = (config.get("sensor_api") or "").rstrip("/")
        self.key = config.get("api_key")
        self.co2_types = config.get("co2_types", {})
        self.last_history = -math.inf

    def get(self, path, params=None):
        if not self.base:
            raise ValueError("Configure sensor_api in settings.local.json")
        headers = {"Accept": "application/json"}
        history = params is not None
        if history:
            if not self.key:
                raise ValueError("Configure the history API key in settings.local.json")
            headers["X-API-Key"] = self.key
        url = self.base + path + ("?" + urlencode(params) if history else "")
        for attempt in range(4):
            if history:
                time.sleep(max(0, 2.01 - (time.monotonic() - self.last_history)))
                self.last_history = time.monotonic()
            try:
                with urlopen(Request(url, headers=headers), timeout=30) as res:
                    return json.load(res)
            except HTTPError as error:
                if error.code in (400, 401, 403, 404) or attempt == 3:
                    raise
                delay = error.headers.get("Retry-After") if error.code in (429, 503) else None
                time.sleep(int(delay) if delay and delay.isdecimal() else 300)
            except (OSError, ValueError):
                if attempt == 3:
                    raise
                time.sleep(300)

    def latest(self, db):
        rows = self.get("/sensor/api/map")
        with db:
            for row in rows:
                if row.get("sensor") in {"pws01", "vs01", "vs02"}:
                    continue
                try:
                    sensor = sensor_id(row["sensor"])
                    mode = row["mode"]
                    fresh = row["fresh"]
                    stamp = parse_latest_time(row["time"])
                    lat, lon = float(row["latitude"]), float(row["longitude"])
                    if not isinstance(fresh, bool) or not (-90 <= lat <= 90 and -180 <= lon <= 180):
                        raise ValueError("Invalid coordinates or freshness")
                    values = row_values(dict(row, timestamp=stamp, temp=row["temperature"]), "latest", self.co2_types)
                except (KeyError, TypeError, ValueError) as error:
                    LOG.warning("Skipped invalid latest record: %s", error)
                    continue
                db.execute(UPSERT, values)
                db.execute("""INSERT INTO installation VALUES (?,?,?,?,?,?)
                    ON CONFLICT(sensor,mode) DO UPDATE SET timestamp=excluded.timestamp,
                    lat=excluded.lat, lon=excluded.lon, fresh=excluded.fresh
                    WHERE excluded.timestamp>=installation.timestamp""",
                    (sensor, mode, stamp, lat, lon, int(fresh)))

    def history(self, db, sensor, start, end):
        sensor = sensor_id(sensor)
        if not start < end:
            raise ValueError("Start must precede end")
        while start < end:
            stop = min(end, start + 7 * 86400)
            params = {"sensor": sensor, "start": start, "end": stop, "limit": 5000}
            seen = set()
            while True:
                page = self.get("/sensor/api/history", params)
                values = [row_values(row, "history", self.co2_types) for row in page["rows"]]
                if any(row[0] != sensor or not start <= row[2] < stop for row in values):
                    raise ValueError("History response did not match requested sensor or time window")
                with db:
                    db.executemany(UPSERT, values)
                cursor = page["next_cursor"]
                if cursor is None:
                    break
                if cursor in seen:
                    raise ValueError("History cursor repeated")
                seen.add(cursor)
                params["cursor"] = cursor
            start = stop

def parse_latest_time(value):
    _, month, day, clock, year = value.split()
    month_number = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split().index(month) + 1
    return date_time(f"{year}-{month_number:02d}-{int(day):02d}T{clock}+09:00")

def main():
    logging.basicConfig(level=logging.INFO)
    parser = argparse.ArgumentParser()
    actions = parser.add_subparsers(dest="action", required=True)
    actions.add_parser("latest")
    ingest = actions.add_parser("import-csv")
    ingest.add_argument("path")
    hist = actions.add_parser("history")
    hist.add_argument("sensor")
    hist.add_argument("start")
    hist.add_argument("end")
    args = parser.parse_args()
    if args.action != "import-csv" and not PublicAPI().base:
        parser.error("Configure sensor_api in settings.local.json for live sensor queries")
    with closing(database()) as db:
        if args.action == "import-csv":
            import_csv(db, args.path)
        elif args.action == "latest":
            PublicAPI().latest(db)
        else:
            PublicAPI().history(db, args.sensor, date_time(args.start), date_time(args.end))

if __name__ == "__main__":
    main()



