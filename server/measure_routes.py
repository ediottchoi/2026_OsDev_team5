"""Measure recommendation response times against a running local server."""
import argparse
import json
import math
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.request import Request, urlopen


def measure(url, body):
    start = time.perf_counter()
    request = Request(url, data=body, headers={"Content-Type":"application/json"})
    with urlopen(request, timeout=15) as response:
        result = json.load(response)
    if result.get("status") != "OK" or not result["data"]["routes"]:
        raise ValueError("Missing route in response")
    return (time.perf_counter()-start)*1000


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("latitude1", type=float)
    parser.add_argument("longitude1", type=float)
    parser.add_argument("latitude2", type=float)
    parser.add_argument("longitude2", type=float)
    parser.add_argument("--server", default="http://127.0.0.1:8000")
    args = parser.parse_args()
    body = json.dumps(dict(start=dict(latitude=args.latitude1, longitude=args.longitude1),
                           destination=dict(latitude=args.latitude2, longitude=args.longitude2))).encode()
    url = args.server.rstrip("/")+"/api/v1/routes/recommend"
    measure(url, body)
    with ThreadPoolExecutor(max_workers=10) as pool:
        times = sorted(pool.map(lambda _: measure(url, body), range(100)))
    p95 = times[math.ceil(len(times)*0.95)-1]
    print(f"100 requests, 10 workers, p95={p95:.1f}ms, target<=1000ms: {p95<=1000}")
