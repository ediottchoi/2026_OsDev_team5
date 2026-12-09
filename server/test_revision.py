import json
import tempfile
import unittest
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import main
import sensors
from environment_estimate import temperature_offsets
from graph import Graph, distance, within_boundary


class RevisionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = patch.object(sensors, "ROOT", Path(self.temp.name))
        root.start()
        self.addCleanup(root.stop)
        self.now = datetime(2026, 12, 9, 14, tzinfo=sensors.KST)
        main.app.state.astar = False
        with closing(sensors.database()) as db, db:
            db.execute("CREATE TABLE weather(timestamp REAL PRIMARY KEY,temp REAL)")
        self.graph = Graph(json.loads((main.ROOT/"osm/gaesin-1km.json").read_text(encoding="utf-8-sig")))

    def record(self, db, sensor, when, value, mode="direct"):
        db.execute(sensors.UPSERT, (sensor,mode,when.timestamp(),value,620,"sensor",-50,"csv","unknown"))

    def test_estimate_fallbacks(self):
        with closing(sensors.database()) as db, db:
            for days in [1, 2, 5, 6, 7]:
                when = self.now-timedelta(days=days)
                db.execute("INSERT INTO weather VALUES (?,?)",(when.timestamp(),27))
                self.record(db,"sensor 15",when,29)
            self.record(db,"sensor 33",self.now-timedelta(days=1),30)
            offsets = temperature_offsets(db,self.now.timestamp())
        self.assertEqual(offsets, {"sensor 15":(2,"asos_hour_offset"),"sensor 33":(3,"asos_7day_offset")})
        point = (36.63,127.45)
        def estimate(ids, references, weather):
            return main.segment_temperature(point, point, ids, {"sensor 15":point}, {}, {}, weather,
                                            0, 50, offsets, references)
        self.assertEqual(estimate([], ["sensor 15"], (27,1))[0],29)
        self.assertEqual(main.temperature_grade(29,{})[:2],("caution",1.5))
        self.assertEqual(estimate(["sensor 33"], [], (27,1))[0],30)
        self.assertEqual(estimate([], [], (27,1))[0],27)
        self.assertIsNone(estimate([], [], None)[0])

    def test_latest_temperature(self):
        stamp = self.now.timestamp()
        with closing(sensors.database()) as db, db:
            for mode in ("mobile","direct"):
                self.record(db,"sensor 15",self.now,30,mode)
            db.execute("INSERT INTO installation VALUES (?,?,?,?,?,?)",("sensor 15","direct",stamp,36.63,127.45,1))
            db.execute("INSERT INTO current_sensor_temperature VALUES (?,?,?,?)",("sensor 15",stamp,28,"corrected"))
        item = main.latest()["data"]["sensors"][0]
        self.assertEqual((item["temperature"],item["data_type"]),(28,"corrected"))

    def test_route_access_and_radius(self):
        st = main.app.state
        st.graph = self.graph
        st.boundary = json.loads((main.ROOT/"osm/boundary.geojson").read_text(encoding="utf-8-sig"))
        st.snapshot = main.refresh(st.graph)
        points = [st.graph.nodes[n] for n in sorted(st.graph.main)
                  if within_boundary(st.graph.nodes[n],st.boundary,holes=False)]
        a = (points[0][0]+0.00001,points[0][1])
        b = next(point for point in points if distance(a,point)>400)
        def request(a,b):
            return main.RouteRequest(start=dict(latitude=a[0],longitude=a[1]),
                                     destination=dict(latitude=b[0],longitude=b[1]))
        route = main.recommend(request(a,b))["data"]["routes"][0]
        geometry = route["geometry"]["coordinates"]
        access = distance(a,geometry[0][::-1])+distance(b,geometry[-1][::-1])
        length = sum(st.graph.edges[e][2] for e in route["segment_ids"])
        self.assertEqual(route["distance_m"],round(access+length))
        self.assertEqual(route["estimated_time_sec"],round((access+length)/1.3))
        center = main.SERVICE_CENTER
        main_component_points = {st.graph.nodes[n] for n in st.graph.main}
        exterior = next(point for point in st.graph.nodes.values()
                        if distance(center,point)<950 and not within_boundary(point,st.boundary,holes=False)
                        and point in main_component_points)
        self.assertTrue(main.recommend(request(exterior,b))["data"]["routes"])
        with self.assertRaises(main.HTTPException) as outside:
            main.recommend(request((36,127),b))
        self.assertEqual(outside.exception.status_code,400)


if __name__ == "__main__":
    unittest.main()
