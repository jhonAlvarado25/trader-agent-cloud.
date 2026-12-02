"""Public-data ORB/FVG research. No account access, keys, trading or order APIs."""
import argparse
import hashlib
import io
import json
import math
import os
from pathlib import Path
from zipfile import ZipFile
import numpy as np
import pandas as pd
import requests
from orb_fvg_co import evaluate, sessions, FEE, SLIP, RR, MINUTE, WINDOW, HOLD, TZ, SYMBOLS

BASE="https://data.binance.vision/data/spot/monthly/klines"
COLS=["open_time","open","high","low","close","volume","close_time","quote_volume","trades","taker_base","taker_quote","ignore"]
# Research assumptions, not claims about current exchange filters.
STEP={"BTCUSDT":0.00001,"ETHUSDT":0.0001}
RISK=.02
DAILY=.024
DD=.06
MIN_NOTIONAL=5.

def utc(s):
    return pd.Timestamp(s,tz="UTC")

def archive_month(symbol, month, cache):
    tag=f"{symbol}-1m-{month}.zip"
    url=f"{BASE}/{symbol}/1m/{tag}"
    p=cache/tag
    check=cache/(tag+".CHECKSUM")
    if not check.exists():
        r=requests.get(url+".CHECKSUM",timeout=(10,60))
        r.raise_for_status()
        check.write_bytes(r.content)
    expected=check.read_text().split()[0].lower()
    if len(expected)!=64 or any(c not in "0123456789abcdef" for c in expected):
        raise ValueError("Invalid SHA256 file")
    if not p.exists():
        r=requests.get(url,timeout=(10,120))
        r.raise_for_status()
        p.write_bytes(r.content)
    raw=p.read_bytes()
    if hashlib.sha256(raw).hexdigest()!=expected:
        raise ValueError(f"Archive checksum mismatch: {tag}")
    with ZipFile(io.BytesIO(raw)) as z:
        members=[n for n in z.namelist() if n.endswith(".csv")]
        if len(members)!=1: raise ValueError("Expected one CSV")
        with z.open(members[0]) as f:
            frame=pd.read_csv(f,names=COLS,usecols=[0,1,2,3,4,5,6])
    for col in ("open_time","close_time"):
        vals=pd.to_numeric(frame[col],errors="raise").astype("int64")
        unit="us" if vals.iloc[0]>=10**15 else "ms"
        frame[col]=pd.to_datetime(vals,unit=unit,utc=True)
    return frame,{"url":url,"sha256":expected,"rows":len(frame)}

def load(symbol,start,end,cache):
    fs=[]; sources=[]
    for period in pd.period_range(start.strftime("%Y-%m"),(end-MINUTE).strftime("%Y-%m"),freq="M"):
        f,s=archive_month(symbol,str(period),cache)
        fs.append(f);sources.append(s)
    d=pd.concat(fs,ignore_index=True).set_index("open_time").sort_index()
    d=d.loc[(d.index>=start)&(d.index<end)]
    expected=pd.date_range(start,end-MINUTE,freq="min")
    if not d.index.equals(expected):
        raise ValueError(f"Missing or duplicated bars: {symbol}")
    vals=d[["open","high","low","close"]].to_numpy(float)
    if not np.isfinite(vals).all() or (vals<=0).any() or (vals[:,2]>np.minimum(vals[:,0],vals[:,3])).any() or (vals[:,1]<np.maximum(vals[:,0],vals[:,3])).any():
        raise ValueError(f"Invalid OHLC: {symbol}")
    if not ((d.close_time>=d.index)&(d.close_time<d.index+MINUTE)).all():
        raise ValueError(f"Invalid candle time: {symbol}")
    return d,sources

def candidates(data,start,end):
    out=[]
    first=start.tz_convert(TZ).date()
    last=end.tz_convert(TZ).date()
    for day in pd.date_range(first,last,freq="D"):
        for s in sessions(day.date()):
            if s<start or s+WINDOW+HOLD>end: continue
            for symbol,d in data.items():
                result=evaluate(d,s,s+WINDOW)
                if result["status"] in ("DATOS INVÁLIDOS","DATOS INCOMPLETOS"):
                    raise ValueError(f"Invalid session: {symbol} {s}")
                if result["status"]=="SEÑAL EXPERIMENTAL":
                    out.append({"symbol":symbol,"session":s,"entry_at":pd.Timestamp(result["confirmed_at"]),"stop":float(result["stop"])})
    return sorted(out,key=lambda x:(x["entry_at"],SYMBOLS.index(x["symbol"])))

def levels(entry,stop,fee,slip):
    paid=entry*(1+slip)*(1+fee)
    sell=(1-slip)*(1-fee)
    risk=paid-stop*sell
    return paid,sell,risk,(paid+RR*risk)/sell

def path_trade(d,at,stop,fee,slip):
    b=d.loc[at:at+HOLD-MINUTE]
    if len(b)!=int(HOLD/MINUTE): raise ValueError("Missing exit bars")
    entry=float(b.iloc[0].open)
    if entry<=stop: return None
    paid,sell,risk,tp=levels(entry,stop,fee,slip)
    marks=[]
    for i,row in enumerate(b.itertuples()):
        # Intrabar adverse path first; adverse gap at open.
        if row.low<=stop:
            exit_price=min(stop,float(row.open)); reason="SL"
        elif row.high>=tp:
            exit_price=tp; reason="TP"
        elif i==len(b)-1:
            marks.append((float(row.high)*sell-paid,float(row.low)*sell-paid))
            exit_price=float(row.close); reason="TIME"
        else:
            marks.append((float(row.high)*sell-paid,float(row.low)*sell-paid))
            continue
        return {"entry":entry,"stop":stop,"tp":tp,"paid":paid,"unit_risk":risk,
                "exit_at":row.Index+MINUTE,"exit_price":exit_price,"reason":reason,
                "unit_pnl":exit_price*sell-paid,"marks":marks}

def portfolio(data,signals,start,end,capital,cost=1.,delay=0):
    cash=float(capital); high=cash; dd=0.; busy=None; day_enter=set(); day_pnl={}; trades=[]; skipped={}
    fee=FEE*cost; slip=SLIP*cost
    def skip(reason): skipped[reason]=skipped.get(reason,0)+1
    for c in signals:
        at=c["entry_at"]+delay*MINUTE
        if c["session"]<start or at+HOLD>end or at>=c["session"]+WINDOW: continue
        day=at.date().isoformat()
        if busy is not None and at<busy: skip("position_open");continue
        if day in day_enter: skip("daily_entry_limit");continue
        if (high-cash)/high>=DD or cash<=0: skip("drawdown_gate");continue
        risk_budget=min(cash*RISK,max(0.,capital*DAILY+day_pnl.get(day,0.)))
        if risk_budget<=0: skip("daily_loss_gate");continue
        t=path_trade(data[c["symbol"]],at,c["stop"],fee,slip)
        if t is None: skip("invalid_open");continue
        qty=min(risk_budget/t["unit_risk"],cash/t["paid"])
        step=STEP[c["symbol"]]
        qty=math.floor(qty/step)*step
        if qty*t["entry"]<MIN_NOTIONAL: skip("min_notional");continue
        before=cash
        for hi,lo in t["marks"]:
            high=max(high,before+qty*hi)
            dd=max(dd,(high-(before+qty*lo))/high)
        pnl=qty*t["unit_pnl"];cash+=pnl
        high=max(high,cash);dd=max(dd,(high-cash)/high)
        busy=t["exit_at"];day_enter.add(day)
        ed=busy.date().isoformat();day_pnl[ed]=day_pnl.get(ed,0.)+pnl
        trades.append(dict(symbol=c["symbol"],session=c["session"].tz_convert(TZ).isoformat(),entry_at=at.isoformat(),exit_at=busy.isoformat(),entry=t["entry"],stop=t["stop"],target=t["tp"],exit=t["exit_price"],reason=t["reason"],qty=qty,net_pnl=pnl,net_r=pnl/(qty*t["unit_risk"]),equity=cash))
    return {"capital":capital,"ending":cash,"return_pct":100*(cash/capital-1),"drawdown_pct":100*dd,"skipped":skipped,"trades":trades}

def metrics(report):
    t=report["trades"];r=np.array([x["net_r"] for x in t]);p=np.array([x["net_pnl"] for x in t]);n=len(t)
    w=int((p>0).sum()); losses=float(-p[p<0].sum()); gains=float(p[p>0].sum())
    pf=gains/losses if losses>0 else None
    if n:
        q=w/n;z=1.96;center=(q+z*z/(2*n))/(1+z*z/n);half=z*math.sqrt(q*(1-q)/n+z*z/(4*n*n))/(1+z*z/n)
        # Bootstrap moving blocks of seven consecutive trading observations; not calendar days.
        rng=np.random.default_rng(20261201)
        length=min(7,n);reps=[]
        for _ in range(2000):
            ix=rng.integers(0,n,size=math.ceil(n/length))
            seq=np.concatenate([(np.arange(length)+i)%n for i in ix])[:n]
            reps.append(float(r[seq].mean()))
        ci=[float(np.quantile(reps,.025)),float(np.quantile(reps,.975))]
    else: center=half=None;ci=None
    return {k:v for k,v in report.items() if k!="trades"}|{"n":n,"wins":w,"win_rate":w/n if n else None,"wilson95":[center-half,center+half] if n else None,
        "profit_factor":pf,"expectancy_r":float(r.mean()) if n else None,"bootstrap95_r_7_trade_blocks":ci}

def test():
    paid,sell,risk,target=levels(100.,99.,FEE,SLIP)
    assert abs((target*sell-paid)/risk-3)<1e-10
    at=utc("2025-01-01")
    idx=pd.date_range(at,periods=int(HOLD/MINUTE),freq="min")
    d=pd.DataFrame({"open":100.,"high":110.,"low":98.,"close":100.},index=idx)
    t=path_trade(d,at,99.,FEE,SLIP)
    assert t["reason"]=="SL" and abs(t["unit_pnl"]/t["unit_risk"]+1)<1e-10
    print("Synthetic path and costs checks: PASS")

def main():
    p=argparse.ArgumentParser()
    p.add_argument("--start",default="2025-11-01")
    p.add_argument("--end",default="2026-11-01",help="Exclusive UTC; complete months only")
    p.add_argument("--capital",type=float,default=250.,help="Hypothetical quote units, not account balance")
    p.add_argument("--out",default="research_output")
    p.add_argument("--self-test",action="store_true")
    a=p.parse_args()
    test()
    if a.self_test:return
    start,end=utc(a.start),utc(a.end)
    if start.day!=1 or end.day!=1 or (end.year-start.year)*12+end.month-start.month<12 or a.capital<=0:raise ValueError("Require >=12 complete months and positive hypothetical capital")
    out=Path(a.out);out.mkdir(parents=True,exist_ok=True)
    cache=Path(os.getenv("ORB_CACHE_DIR",".orb_cache"));cache.mkdir(parents=True,exist_ok=True)
    data={};sources={}
    for sym in SYMBOLS:
        data[sym],sources[sym]=load(sym,start,end,cache)
    signals=candidates(data,start,end)
    days=(end-start).days
    cut1=start+pd.Timedelta(days=int(days*.6));cut2=start+pd.Timedelta(days=int(days*.8))
    segments={"research":(start,cut1),"validation":(cut1,cut2),"holdout":(cut2,end),"oos_combined_frozen":(cut1,end)}
    result={"method":"fixed ORB/FVG; Spot LONG; chronological independent segment accounts; no actual orders","data_start":start.isoformat(),"data_end_exclusive":end.isoformat(),"sources":sources,"candidate_count":len(signals),"assumptions":{"capital":a.capital,"risk_fraction":RISK,"daily_realized_limit":DAILY,"entry_drawdown_gate":DD,"fee_per_side":FEE,"slippage_per_side":SLIP,"qty_steps_assumed":STEP,"min_notional_assumed":MIN_NOTIONAL,"drawdown":"conservative minute high-low and realized; no intrabar certainty"},"segments":{}}
    rows=[]
    for name,(lo,hi) in segments.items():
        section={"start":lo.isoformat(),"end_exclusive":hi.isoformat(),"variants":{}}
        for label,cost,delay in [("base",1.,0),("cost_1_5x",1.5,0),("cost_2x",2.,0),("one_minute_delay",1.,1)]:
            run=portfolio(data,signals,lo,hi,a.capital,cost,delay)
            section["variants"][label]=metrics(run)
            rows.extend({"segment":name,"variant":label,**x} for x in run["trades"])
        section["by_symbol_session"]={}
        for sym in SYMBOLS:
            for hour in (7,18):
                subset=[x for x in signals if x["symbol"]==sym and x["session"].tz_convert(TZ).hour==hour]
                section["by_symbol_session"][f"{sym}_{hour}"]=metrics(portfolio(data,subset,lo,hi,a.capital))
        result["segments"][name]=section
    base=result["segments"]["oos_combined_frozen"]["variants"]["base"]
    stress=result["segments"]["oos_combined_frozen"]["variants"]["cost_2x"]
    holdout=result["segments"]["holdout"]["variants"]["base"]
    checks={"oos_100_trades":base["n"]>=100,"oos_pf_1_25":(base["profit_factor"] or 0)>=1.25,"oos_expectancy_0_15r":(base["expectancy_r"] or 0)>=.15,
            "oos_bootstrap_lower_positive":bool(base["bootstrap95_r_7_trade_blocks"] and base["bootstrap95_r_7_trade_blocks"][0]>0),
            "oos_dd_under_6pct":base["drawdown_pct"]<=6.,"stress_positive_pf_and_dd":(stress["expectancy_r"] or 0)>0 and (stress["profit_factor"] or 0)>1 and stress["drawdown_pct"]<=6.,
            "holdout_positive":holdout["return_pct"]>0}
    result["preliminary_checks"]=checks
    result["decision"]="RESEARCH_ONLY; REAL BLOCKED; further audit, per-segment sample, calendar-day bootstrap, forward PAPER and execution validation required"
    (out/"report.json").write_text(json.dumps(result,indent=2,allow_nan=False),encoding="utf-8")
    pd.DataFrame(rows).to_csv(out/"trades.csv",index=False)
    print(json.dumps({"checks":checks,"oos":base,"holdout":holdout,"decision":result["decision"]},indent=2,allow_nan=False))

if __name__=="__main__":main()
