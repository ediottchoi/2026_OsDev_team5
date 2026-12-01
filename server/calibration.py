"""Five-feature temperature calibration against hourly Cheongju ASOS."""
import hashlib
import json
import math
from collections import defaultdict
from datetime import datetime

from sensors import KST, ROOT

FEATURES = ("temp", "hour_sin", "hour_cos", "temp_diff", "co2_log")


def hourly_readings(db, start, end, sensor=None):
    query = """
        WITH minutes AS (
            SELECT sensor, CAST(timestamp/60 AS INTEGER) AS minute,
                AVG(CASE WHEN temp BETWEEN -40 AND 60
                  AND NOT (sensor IN ('sensor 31','sensor 32') AND temp=0)
                  THEN temp END) AS temp,
                AVG(CASE WHEN co2 BETWEEN 400 AND 60000 THEN co2 END) AS co2
            FROM reading
            WHERE mode='direct' AND source!='latest' AND timestamp>=? AND timestamp<?
    """
    params = (start, end)
    if sensor is not None:
        query += " AND sensor=?"
        params += (sensor,)
    query += """
            GROUP BY sensor, minute
        )
        SELECT sensor, CAST(minute/60 AS INTEGER)*3600 AS hour, AVG(temp), AVG(co2)
        FROM minutes GROUP BY sensor, hour ORDER BY sensor, hour
    """
    hours = defaultdict(dict)
    for name, stamp, temp, co2 in db.execute(query, params):
        hours[name][stamp] = temp, co2
    return hours


def feature_row(hours, stamp):
    current = hours.get(stamp)
    previous = hours.get(stamp - 3600)
    if not current or not previous:
        return None
    temp, co2 = current
    previous_temp, _ = previous
    if temp is None or previous_temp is None or co2 is None or co2 <= 0:
        return None
    phase = math.tau * datetime.fromtimestamp(stamp, KST).hour / 24
    return dict(zip(FEATURES, (temp, math.sin(phase), math.cos(phase),
                               temp - previous_temp, math.log10(co2))))


def predict(model, features):
    if not model or not features or set(model.get("coefficients", {})) != set(FEATURES):
        return None
    return model["intercept"] + sum(model["coefficients"][name] * features[name] for name in FEATURES)


def load_models(config):
    path = ROOT / config.get("calibration_file", "calibration.json")
    models = json.loads(path.read_text(encoding="utf-8-sig")) if path.exists() else {}
    return {**models, **config.get("calibration", {})}


def fit(db, start, split, end):
    import numpy as np

    if not start < split < end:
        raise ValueError("Expected start < split < end")
    db.execute("CREATE TABLE IF NOT EXISTS weather (timestamp REAL PRIMARY KEY, temp REAL NOT NULL)")
    weather = dict(db.execute("SELECT timestamp,temp FROM weather WHERE timestamp>=? AND timestamp<?",
                              (start, end)))
    models = {}
    for sensor, hours in hourly_readings(db, start, end).items():
        rows = []
        for stamp in sorted(hours.keys() & weather.keys()):
            features = feature_row(hours, stamp)
            if features:
                rows.append((stamp, [features[name] for name in FEATURES], weather[stamp]))
        training = [(x, y) for stamp, x, y in rows if stamp < split]
        testing = [(x, y) for stamp, x, y in rows if stamp >= split]
        if len(training) <= len(FEATURES) or not testing:
            continue
        x, y = map(np.asarray, zip(*training))
        design = np.column_stack((np.ones(len(training)), x))
        weights, _, rank, _ = np.linalg.lstsq(design, y, rcond=None)
        if rank != design.shape[1]:
            continue
        x_test, y_test = map(np.asarray, zip(*testing))
        errors = weights[0] + x_test @ weights[1:] - y_test
        raw_errors = x_test[:, 0] - y_test
        signature = hashlib.sha256(weights.astype("<f8").tobytes()).hexdigest()[:12]
        models[sensor] = dict(reference="KMA ASOS 131", version="multiple-linear-v1-" + signature,
            intercept=float(weights[0]), coefficients=dict(zip(FEATURES, map(float, weights[1:]))),
            train_hours=len(training), test_hours=len(testing),
            start=datetime.fromtimestamp(start, KST).isoformat(),
            split=datetime.fromtimestamp(split, KST).isoformat(),
            end_exclusive=datetime.fromtimestamp(end, KST).isoformat(),
            mae=float(np.abs(errors).mean()), rmse=float(np.sqrt(np.mean(errors**2))),
            raw_mae=float(np.abs(raw_errors).mean()), raw_rmse=float(np.sqrt(np.mean(raw_errors**2))))
    if not models:
        raise ValueError("No sensors with sufficient paired ASOS training and test hours")
    return models
