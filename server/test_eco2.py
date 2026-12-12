import csv
from contextlib import closing
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import main
from graph import Graph


class Eco2Tests(unittest.TestCase):
    def test_thresholds_and_combination(self):
        for value, expected in [(999,1),(1000,1.5),(1999,1.5),(2000,2.5),(None,1)]:
            self.assertEqual(main.comfort_fields(20,value,{})['comfort_multiplier'],expected)
        self.assertEqual(main.comfort_fields(36,2500,{})['comfort_multiplier'],4)
        self.assertEqual(main.comfort_fields(None,2500,{})['comfort_level'],'uncomfortable')
        self.assertIsNone(main.comfort_fields(None,None,{})['comfort_score'])
        self.assertEqual(main.comfort_fields(20,1500,{'eco2_thresholds':[1600,3000]})['comfort_multiplier'],1)

    def test_reading_filter_and_average(self):
        with sqlite3.connect(':memory:') as db:
            db.execute('CREATE TABLE reading(sensor,mode,timestamp,co2,co2_type)')
            rows = [('sensor 07','mobile',9900,800,'unknown'),
                    ('sensor 07','mobile',10000,1200,'eCO2'),
                    ('sensor 07','mobile',9600,5000,'eCO2'),
                    ('sensor 07','mobile',10000,60001,'eCO2'),
                    ('sensor 15','mobile',8100,2500,'eCO2'),
                    ('sensor 31','mobile',10001,2500,'eCO2'),
                    ('sensor 01','direct',10000,2500,'CO2'),
                    ('sensor 02','direct',10000,2500,'unknown')]
            db.executemany('INSERT INTO reading VALUES (?,?,?,?,?)',rows)
            self.assertEqual(main.eco2_observations(db,10000,{}),{'sensor 07':(1000,10000)})
            result = main.eco2_observations(db,10000,{'co2_types':{'sensor 02':'eCO2'}})
            self.assertIn('sensor 02', result)

    def test_neighbor_and_missing(self):
        a=(36.628,127.456)
        observed={'sensor 07':(2500,10000)}
        positions={'sensor 07':a}
        self.assertEqual(main.segment_eco2(a,a,[],positions,observed,10000,50)[0],2500)
        self.assertIsNone(main.segment_eco2((37,128),(37,128),[],positions,observed,10000,50)[0])

    def test_live_refresh_uses_gas_without_valid_temperature(self):
        import sensors
        graph=self.make_graph()
        a,b,_=graph.edges['10:0']
        point=tuple((x+y)/2 for x,y in zip(graph.nodes[a],graph.nodes[b]))
        with tempfile.TemporaryDirectory() as tmp:
            cfg={'database':str(Path(tmp)/'test.sqlite3')}
            with patch.object(sensors,'settings',return_value=cfg),patch.object(main,'settings',return_value=cfg),patch.object(main,'load_models',return_value={}),patch.object(main.time,'time',return_value=10000):
                with closing(sensors.database()) as db, db:
                    db.execute('INSERT INTO installation VALUES (?,?,?,?,?,?)',('sensor 07','mobile',10000,*point,1))
                    db.execute('INSERT INTO reading VALUES (?,?,?,?,?,?,?,?,?)',('sensor 07','mobile',10000,None,2500,None,None,'test','eCO2'))
                costs,_,_=main.refresh(graph)
                self.assertEqual(costs['10:0']['eco2_ppm'],2500)
                self.assertEqual(costs['10:0']['comfort_multiplier'],2.5)
                with closing(sensors.database()) as db, db:
                    db.execute('UPDATE reading SET co2=600')
                costs,_,_=main.refresh(graph)
                self.assertEqual(costs['10:0']['comfort_multiplier'],1)

    def make_graph(self):
        # Short path through node 2, slightly longer bypass through node 3.
        return Graph({'elements':[
            {'type':'node','id':1,'lat':36.628,'lon':127.456},
            {'type':'node','id':2,'lat':36.628,'lon':127.457},
            {'type':'node','id':3,'lat':36.6285,'lon':127.457},
            {'type':'node','id':4,'lat':36.628,'lon':127.458},
            {'type':'way','id':10,'nodes':[1,2,4]},
            {'type':'way','id':20,'nodes':[1,3,4]}]})

    def test_route_changes_with_only_eco2(self):
        graph=self.make_graph()
        live={k:dict(walking_time_sec=e[2]/1.3,temperature=20,weight=e[2]/1.3) for k,e in graph.edges.items()}
        mapped={'10:0':['sensor 07']}
        positions={'sensor 07':graph.nodes[2]}
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'scenarios.csv'
            path.write_text('scenario_id,sensor_id,temperature_c,eco2_ppm\nclean,,20,600\nhigh,,20,600\nhigh,sensor 07,20,2500\nlegacy,,20\n',encoding='utf-8')
            cfg={'scenario_csv':str(path),'neighbor_temperature_radius_m':0,'neighbor_eco2_radius_m':0}
            costs={name:main.scenario_costs(name,cfg,live,mapped,graph,positions)[0] for name in ['clean','high','legacy']}
            paths={name:graph.path(1,4,{k:v['weight'] for k,v in cost.items()})[1] for name,cost in costs.items()}
            self.assertEqual(paths['clean'],['10:0','10:1'])
            self.assertEqual(paths['high'],['20:0','20:1'])
            self.assertEqual(paths['legacy'],paths['clean'])
            self.assertTrue(all(v['eco2_ppm'] is None for v in costs['legacy'].values()))
            with patch.object(main,'settings',return_value=cfg):
                main.app.state.graph=graph
                main.app.state.snapshot=(live,positions,mapped)
                main.app.state.astar=False
                request=main.RouteRequest(start=main.Point(latitude=36.628,longitude=127.456),destination=main.Point(latitude=36.628,longitude=127.458),scenario_id='high')
                result=main.recommend(request)['data']
                self.assertEqual(len(result['routes']),2)
                self.assertEqual(result['routes'][1]['segment_ids'],paths['high'])

    def test_invalid_scenario_eco2(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'scenarios.csv'
            for value in ['nan','inf','399','60001','abc']:
                path.write_text('scenario_id,sensor_id,temperature_c,eco2_ppm\nbad,,20,'+value,encoding='utf-8')
                with self.assertRaises(ValueError):
                    main.read_scenarios({'scenario_csv':str(path)})


if __name__ == '__main__':
    unittest.main()
