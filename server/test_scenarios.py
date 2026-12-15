import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

import main
from graph import Graph


class ScenarioTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cfg=json.loads((main.ROOT/'settings.demo.json').read_text(encoding='utf-8'))
        cls.graph=Graph(json.loads((main.ROOT/'osm/gaesin-1km.json').read_text(encoding='utf-8-sig')))
        with closing(sqlite3.connect('file:'+str(main.ROOT/cls.cfg['database'])+'?mode=ro',uri=True)) as db:
            cls.positions={s:(lat,lon,stamp,fresh) for s,lat,lon,stamp,fresh in db.execute('SELECT sensor,lat,lon,timestamp,fresh FROM installation')}
        cls.mapped={cls.graph.nearest_edge(p[:2]):[s] for s,p in cls.positions.items()}
        cls.live={k:dict(walking_time_sec=e[2]/1.3,temperature_weight=e[2]/1.3,weight=e[2]/1.3) for k,e in cls.graph.edges.items()}
        cls.request=json.loads((main.ROOT/'demo-request.json').read_text(encoding='utf-8'))
        cls.names=sorted(n for n in main.read_scenarios(cls.cfg) if n[:2] in ['01','02','03','04','05'])

    def recommend(self,name,mode):
        main.app.state.graph=self.graph
        main.app.state.snapshot=(self.live,self.positions,self.mapped)
        main.app.state.astar=False
        req=dict(self.request,scenario_id=name,route_mode=mode)
        with patch.object(main,'settings',return_value=self.cfg):
            return main.recommend(main.RouteRequest(**req))['data']

    def test_preserved_and_added_scenarios(self):
        self.assertEqual(len(main.read_scenarios(self.cfg)),5)
        self.assertEqual(len(self.names),5)

    def test_all_five_actual_graph_routes(self):
        counts=[]
        for name in self.names:
            data=self.recommend(name,'temperature_co2')
            counts.append(len(data['routes']))
            self.assertEqual(data['scenario']['gas_type'],'eCO2')
            self.assertTrue(all(s['co2_ppm'] is None for r in data['routes'] for s in r['segments']))
        self.assertEqual(counts,[2,2,2,2,2])

    def test_mode_separation(self):
        for name in self.names:
            self.assertEqual(len(self.recommend(name,'shortest')['routes']),1)
            costs,_=main.scenario_costs(name,self.cfg,self.live,self.mapped,self.graph,self.positions)
            near=[self.graph.candidates((self.request[k]['latitude'],self.request[k]['longitude'])) for k in ['start','destination']]
            seconds=[{n:d/1.3 for n,d in ns.items()} for ns in near]
            expected=self.graph.route(*seconds,{k:v['temperature_weight'] for k,v in costs.items()})[1]
            result=self.recommend(name,'temperature')
            if len(result['routes'])==2:
                self.assertEqual(result['routes'][1]['segment_ids'],expected)
            self.assertTrue(all(v['weight']>=v['temperature_weight'] for v in costs.values()))

    def test_five_distinct_routes_and_astar(self):
        routes=[self.recommend(name,'temperature_co2')['routes'][1] for name in self.names]
        self.assertEqual(len({tuple(r['segment_ids']) for r in routes}),5)
        lengths={k:e[2] for k,e in self.graph.edges.items()}
        for i,first in enumerate(routes):
            for second in routes[i+1:]:
                a,b=set(first['segment_ids']),set(second['segment_ids'])
                similarity=sum(lengths[e] for e in a&b)/sum(lengths[e] for e in a|b)
                self.assertLessEqual(similarity,.70)
        for name,expected in zip(self.names,routes):
            self.recommend(name,'temperature_co2')
            main.app.state.astar=True
            with patch.object(main,'settings',return_value=self.cfg):
                actual=main.recommend(main.RouteRequest(**dict(self.request,scenario_id=name)))['data']['routes'][1]
            self.assertEqual(actual['segment_ids'],expected['segment_ids'])

    def test_demo_preset(self):
        with patch.object(main,'settings',return_value=self.cfg):
            data=main.list_scenarios()['data']
        self.assertEqual(data['demo_route']['start'],self.request['start'])
        self.assertEqual(len(data['scenarios']),5)

    def test_legacy_and_invalid_csv(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'s.csv'
            cfg=dict(self.cfg,scenario_csv=str(path))
            path.write_text('scenario_id,sensor_id,temperature_c\nlegacy,,22\n',encoding='utf-8')
            costs,_=main.scenario_costs('legacy',cfg,self.live,self.mapped,self.graph,self.positions)
            self.assertTrue(all(v['eco2_ppm'] is None and v['weight']==v['temperature_weight'] for v in costs.values()))
            for value in ['nan','inf','399','60001','bad']:
                path.write_text('scenario_id,sensor_id,temperature_c,eco2_ppm\nbad,,22,'+value,encoding='utf-8')
                with self.assertRaises(ValueError):
                    main.read_scenarios(cfg)

    def test_thresholds(self):
        self.assertEqual([main.scenario_eco2_grade(v,{})[1] for v in [None,999,1000,1999,2000]],[0,0,0.5,0.5,1.5])


if __name__=='__main__':
    unittest.main()
