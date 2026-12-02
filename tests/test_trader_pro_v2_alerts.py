import tempfile
import unittest
from pathlib import Path
import pandas as pd
from trader_pro_v2_alerts import inspect_market,session_at,once,classify,status_message,RISK_MAX,RR

class V2Tests(unittest.TestCase):
    def test_sessions(self):
        self.assertEqual(session_at(pd.Timestamp("2026-12-02T00:30:00Z")).hour,23)
        self.assertEqual(session_at(pd.Timestamp("2026-12-01T12:05:00Z")).hour,12)
        self.assertIsNone(session_at(pd.Timestamp("2026-12-01T18:00:00Z")))
    def test_stale(self):
        now=pd.Timestamp("2026-12-01T12:30:00Z")
        idx=pd.date_range(end=now-pd.Timedelta(minutes=1),periods=25,freq="min")
        raw=pd.DataFrame({"open_time":idx,"close_time":idx+pd.Timedelta(seconds=59),
                          "open":100.,"high":101.,"low":99.,"close":100.,"volume":2.})
        self.assertEqual(inspect_market(raw,now)[1],100.)
        with self.assertRaises(ValueError): inspect_market(raw,now+pd.Timedelta(minutes=5))
    def test_delivery_dedup(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/"state.json"; keys=set(); sent=[]
            self.assertTrue(once("a","message",keys,sent.append,path))
            self.assertFalse(once("a","message",keys,sent.append,path))
            self.assertEqual(sent,["message"])
            def fail(_): raise RuntimeError("fail")
            with self.assertRaises(RuntimeError): once("b","message",keys,fail,path)
            self.assertNotIn("b",keys)
    def test_no_actionable(self):
        now=pd.Timestamp("2026-12-01T12:10:00Z");s=session_at(now)
        r={"status":"SEÑAL EXPERIMENTAL","confirmed_at":now.isoformat()}
        self.assertIn("NO OPERAR",classify(r,now,s))
        self.assertIn("Sin instrucciones de compra",status_message(now,s,[],"APERTURA"))
        self.assertEqual(RISK_MAX,.02); self.assertEqual(RR,3)
if __name__=="__main__": unittest.main()
