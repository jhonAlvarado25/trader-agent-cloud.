import unittest
import pandas as pd
from orb_fvg_co import sessions, candles, evaluate, levels, replay

class OrbTest(unittest.TestCase):
    def setUp(self):
        self.s=sessions("2026-12-01")[0]
        idx=pd.date_range(self.s,periods=360,freq="min")
        self.df=pd.DataFrame(dict(open_time=idx,close_time=idx+pd.Timedelta(seconds=59),
                                  open=100.,high=101.,low=99.,close=100.))
        for i,values in {5:(101,102,101,102),6:(102,105,102,104),7:(104,106,103,105),
                         8:(104,105,102.5,104.5)}.items():
            self.df.loc[i,["open","high","low","close"]]=values
    def test_colombia(self):
        self.assertEqual(self.s.hour,12)
        self.assertEqual(sessions("2026-12-01")[1].hour,23)
        self.assertEqual(sessions("2026-06-01")[0].hour,12)
    def test_closed_and_confirmation(self):
        t=self.s+pd.Timedelta(minutes=8)
        self.assertEqual(evaluate(candles(self.df,t),self.s,t)["status"],"ESPERANDO RETROCESO")
        t+=pd.Timedelta(minutes=1)
        r=evaluate(candles(self.df,t),self.s,t)
        self.assertEqual(r["status"],"SEÑAL EXPERIMENTAL")
        self.assertEqual(r["stop"],101)
        self.assertEqual(r["confirmed_at"],t.isoformat())
    def test_missing(self):
        t=self.s+pd.Timedelta(minutes=9)
        self.assertEqual(evaluate(candles(self.df.drop(index=2),t),self.s,t)["status"],"DATOS INCOMPLETOS")
    def test_cost_adjusted_rr(self):
        r=levels(105,101)
        net=r["target"]*.9998*.999-105*1.0002*1.001
        self.assertAlmostEqual(net/r["unit_risk"],3.0)
    def test_no_forced_entry(self):
        t=self.s+pd.Timedelta(hours=2)
        d=self.df.copy()
        d[["open","high","low","close"]]=[100.,101.,99.,100.]
        self.assertEqual(evaluate(candles(d,t),self.s,t)["status"],"SESIÓN CERRADA SIN SEÑAL")
    def test_replay_next_open_stop_first(self):
        self.df.loc[9,["open","high","low","close"]]=[105.,150.,99.,110.]
        now=self.s+pd.Timedelta(days=1)
        r=replay(self.df,now,days=1)[0]
        self.assertEqual(r["status"],"SIMULADA")
        self.assertEqual(r["entry"],105.)
        self.assertEqual(r["exit_reason"],"STOP")
        self.assertAlmostEqual(r["net_r"],-1.0)

if __name__=="__main__": unittest.main()
