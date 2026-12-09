from collections import defaultdict
from datetime import datetime
from statistics import mean, median

from sensors import KST


def temperature_offsets(db, now):
    """Compare complete sensor hours with the same ASOS hour, using KST groups."""
    current_hour = int(now // 3600) * 3600
    current = datetime.fromtimestamp(now, KST)
    matching = defaultdict(list)
    recent = defaultdict(list)
    rows = db.execute("""
        SELECT sensor, w.timestamp, AVG(r.temp) - w.temp
        FROM weather w JOIN reading r
          ON r.timestamp >= w.timestamp AND r.timestamp < w.timestamp + 3600
        WHERE w.timestamp >= ? AND w.timestamp < ? AND r.mode = 'direct'
          AND r.temp BETWEEN -40 AND 60
          AND NOT (r.sensor IN ('sensor 31','sensor 32') AND r.temp = 0)
        GROUP BY sensor, w.timestamp
    """, (current_hour - 60 * 86400, current_hour))
    for sensor, stamp, difference in rows:
        when = datetime.fromtimestamp(stamp, KST)
        if when.hour == current.hour and (when.weekday() >= 5) == (current.weekday() >= 5):
            matching[sensor].append(difference)
        if stamp >= current_hour - 7 * 86400:
            recent[sensor].append(difference)
    offsets = {sensor: (median(values), "asos_7day_offset") for sensor, values in recent.items()}
    for sensor, values in matching.items():
        if len(values) >= 5:
            offsets[sensor] = (mean(values), "asos_hour_offset")
    return offsets
