import csv
import sys
import logging
from datetime import datetime, timedelta
from urllib.parse import urlencode
from urllib.request import urlopen
from contextlib import closing

from sensors import KST, database, date_time, optional

def import_asos(db, path):
    for encoding in ("utf-8-sig", "cp949"):
        try:
            with open(path, encoding=encoding, newline="") as file:
                rows = list(csv.DictReader(file))
            break
        except UnicodeDecodeError:
            if encoding == "cp949":
                raise
    values = {}
    for row in rows:
        if not {"지점", "일시", "기온(°C)"} <= row.keys():
            raise ValueError("ASOS CSV 헤더에 지점, 일시, 기온(°C)이 필요합니다.")
        if row["지점"] != "131":
            continue
        temp = optional(row["기온(°C)"], float)
        if temp is not None and row.get("기온 QC플래그") not in {"1","9"}:
            values[date_time(row["일시"])] = temp
    with db:
        db.execute("CREATE TABLE IF NOT EXISTS weather (timestamp REAL PRIMARY KEY, temp REAL NOT NULL)")
        db.executemany("INSERT OR REPLACE INTO weather VALUES (?,?)", values.items())
    print(f"청주 ASOS 131 시간 관측 {len(values)}건 저장")

def parse_hourly(text):
    values = {}
    for line in text.splitlines():
        columns = line.split()
        if len(columns)<12 or not columns[0].isdigit() or columns[1]!="131":
            continue
        temp=float(columns[11])
        if -50<=temp<=60:
            stamp=datetime.strptime(columns[0],"%Y%m%d%H%M").replace(tzinfo=KST)
            values[stamp.timestamp()]=temp
    return values

def sync_weather(stop,key):
    while not stop.is_set():
        end=datetime.now(KST).replace(minute=0,second=0,microsecond=0)
        start=end-timedelta(hours=3)
        params=urlencode(dict(tm1=start.strftime("%Y%m%d%H%M"),
                              tm2=end.strftime("%Y%m%d%H%M"),
                              stn=131,help=0,disp=0,authKey=key))
        try:
            with urlopen("https://apihub.kma.go.kr/api/typ01/url/kma_sfctm3.php?"+params,timeout=20) as response:
                values=parse_hourly(response.read().decode("ascii",errors="ignore"))
            if not values:
                raise ValueError("No valid ASOS observations")
            with closing(database()) as db, db:
                db.execute("CREATE TABLE IF NOT EXISTS weather (timestamp REAL PRIMARY KEY, temp REAL NOT NULL)")
                db.executemany("INSERT OR REPLACE INTO weather VALUES (?,?)",values.items())
        except (OSError,ValueError) as failure:
            # 기상청 API허브는 자주 응답 없이 시간 초과가 나므로 실패하면 1분 뒤 다시 시도합니다.
            logging.getLogger(__name__).warning("ASOS fetch failed (%s), retry in 1 min",type(failure).__name__)
            stop.wait(60)
            continue
        stop.wait(3600)

if __name__ == "__main__":
    with closing(database()) as db:
        import_asos(db, sys.argv[1])

