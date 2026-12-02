"""V3 fixed-hypothesis multi-strategy research. Public data only; no trade routing."""
from __future__ import annotations
import json
import math
from pathlib import Path
import numpy as np
import pandas as pd
from orb_fvg_research import load, metrics, levels, utc, FEE, SLIP, STEP, MIN_NOTIONAL, RISK, DAILY, DD
from orb_fvg_co import MINUTE, SYMBOLS, TZ

START=utc("2025-11-01")
END=utc("2026-11-01")
CAPITAL=250.
HOLD=pd.Timedelta(hours=12)
STRATEGIES=("trend_following","ema_pullback","volume_breakout","rsi_divergence","momentum")
ATR_MULT=1.5
# These are exploratory hypotheses, not calibrated or approved parameters.

def features(d):
    if not np.isfinite(d.volume.to_numpy(float)).all() or (d.volume<0).any():
        raise ValueError("Invalid volume")
    # Right label is the time the completed 15-minute candle becomes observable.
    x=d.resample("15min",closed="left",label="right").agg(
        {"open":"first","high":"max","low":"min","close":"last","volume":"sum"})
    x=x[d.close.resample("15min",closed="left",label="right").count()==15].copy()
    for n in (20,50,200): x[f"ema{n}"]=x.close.ewm(span=n,adjust=False,min_periods=n).mean()
    prev=x.close.shift(1)
    tr=pd.concat([x.high-x.low,(x.high-prev).abs(),(x.low-prev).abs()],axis=1).max(axis=1)
    x["atr"]=tr.ewm(alpha=1/14,adjust=False,min_periods=14).mean()
    diff=x.close.diff()
    up=diff.clip(lower=0).ewm(alpha=1/14,adjust=False,min_periods=14).mean()
    down=(-diff.clip(upper=0)).ewm(alpha=1/14,adjust=False,min_periods=14).mean()
    x["rsi"]=100-100/(1+up/down.replace(0,np.nan))
    x.loc[(down==0)&(up>0),"rsi"]=100
    x.loc[(down==0)&(up==0),"rsi"]=50
    x["relative_volume"]=x.volume/x.volume.shift(1).rolling(20).mean().replace(0,np.nan)
    x["prev_high20"]=x.high.shift(1).rolling(20).max()
    x["roc4"]=x.close/x.close.shift(4)-1
    # Pivots observed two bars after the low; no use of future candles at the signal time.
    pivot=x.low.shift(2)
    is_pivot=(pivot<x.low.shift(4))&(pivot<x.low.shift(3))&(pivot<x.low.shift(1))&(pivot<x.low)
    p_low=pivot.where(is_pivot);p_rsi=x.rsi.shift(2).where(is_pivot)
    prior_low=p_low.ffill().shift(1);prior_rsi=p_rsi.ffill().shift(1)
    x["divergence"]=is_pivot&(p_low<prior_low)&(p_rsi>prior_rsi)&(p_rsi<40)&(x.close>x.open)
    return x

def masks(x):
    up=(x.ema20>x.ema50)&(x.ema50>x.ema200)&(x.close>x.ema20)
    crossed=lambda a,b: (a>b)&(a.shift(1)<=b.shift(1))
    return {
      "trend_following": crossed(x.ema20,x.ema50)&(x.close>x.ema200),
      "ema_pullback": up&(x.low<=x.ema20)&(x.close>x.ema20)&(x.close>x.open),
      "volume_breakout": (x.close>x.prev_high20)&(x.relative_volume>=1.5)&(x.close>x.ema50),
      "rsi_divergence":x.divergence,
      "momentum":up&(x.roc4>.006)&(x.roc4.shift(1)<=.006)&(x.relative_volume>=1.2),
    }

def make_signals(data):
    result={k:[] for k in STRATEGIES}
    for symbol,d in data.items():
        x=features(d)
        for name,mask in masks(x).items():
            for at,row in x[mask & x.atr.notna()].iterrows():
                if at not in d.index or at+HOLD>END: continue
                stop=float(row.close-ATR_MULT*row.atr)
                if stop<=0 or (row.close-stop)/row.close < 2*(FEE+SLIP): continue
                result[name].append({"symbol":symbol,"at":at,"stop":stop})
    for k in result:result[k].sort(key=lambda s:(s["at"],SYMBOLS.index(s["symbol"])))
    return result

def trade_path(d,at,stop,fee,slip):
    b=d.loc[at:at+HOLD-MINUTE]
    if len(b)!=int(HOLD/MINUTE): raise ValueError("Missing execution bars")
    entry=float(b.open.iloc[0])
    if not 0<stop<entry: return None
    paid,sell,unit_risk,tp=levels(entry,stop,fee,slip)
    # SL first when both touch. No favorable gap improvement at TP.
    sl=np.flatnonzero(b.low.to_numpy()<=stop)
    target=np.flatnonzero(b.high.to_numpy()>=tp)
    i=min(int(sl[0]) if len(sl) else len(b),int(target[0]) if len(target) else len(b),len(b)-1)
    bar=b.iloc[i]
    if len(sl) and int(sl[0])==i:
        reason="SL";px=min(stop,float(bar.open))
    elif len(target) and int(target[0])==i:
        reason="TP";px=tp
    else:
        reason="TIME";px=float(bar.close)
    # Conservative intrabar drawdown: use high/low on bars preceding exit.
    # On the exit bar, include the adverse realized fill; do not include post-exit extremes.
    prior=b.iloc[:i]
    hi=prior.high.to_numpy(float)*sell-paid
    lo=prior.low.to_numpy(float)*sell-paid
    return {"entry":entry,"stop":stop,"target":tp,"paid":paid,"unit_risk":unit_risk,
      "exit":px,"exit_at":b.index[i]+MINUTE,"reason":reason,
      "unit_pnl":px*sell-paid,"hi":hi,"lo":lo}

def simulate(data,signals,start,end,cost=1.,delay=0):
    fee=FEE*cost;slip=SLIP*cost;cash=CAPITAL;peak=cash;dd=0.;busy=None
    days=set();pnl_by_day={};trades=[];skipped={};halted=False
    def skip(reason):skipped[reason]=skipped.get(reason,0)+1
    for c in signals:
        at=c["at"]+delay*MINUTE
        if c["at"]<start or at+HOLD>end:continue
        day=at.date().isoformat()
        if halted or dd>=DD:halted=True;skip("drawdown_gate");continue
        if busy is not None and at<busy:skip("position_open");continue
        if day in days:skip("daily_entry_limit");continue
        budget=min(cash*RISK,max(0.,CAPITAL*DAILY+pnl_by_day.get(day,0.)))
        if budget<=0:skip("daily_loss_gate");continue
        t=trade_path(data[c["symbol"]],at,c["stop"],fee,slip)
        if t is None:skip("invalid_entry");continue
        step=STEP[c["symbol"]]
        q=math.floor(min(budget/t["unit_risk"],cash/t["paid"])/step)*step
        if q*t["entry"]<MIN_NOTIONAL:skip("min_notional");continue
        # No borrowed money; estimate risk incl. entry and exit costs.
        if q*t["unit_risk"]>budget+1e-8 or q*t["paid"]>cash+1e-8:raise AssertionError("Risk or cash breach")
        for hi,lo in zip(t["hi"],t["lo"]):
            peak=max(peak,cash+q*hi);dd=max(dd,(peak-(cash+q*lo))/peak)
        pnl=q*t["unit_pnl"];cash+=pnl;peak=max(peak,cash);dd=max(dd,(peak-cash)/peak)
        busy=t["exit_at"];days.add(day);ed=busy.date().isoformat()
        pnl_by_day[ed]=pnl_by_day.get(ed,0.)+pnl
        trades.append({"symbol":c["symbol"],"entry_at":at.isoformat(),"exit_at":busy.isoformat(),
         "entry":t["entry"],"stop":t["stop"],"target":t["target"],"exit":t["exit"],"reason":t["reason"],
         "qty":q,"net_pnl":pnl,"net_r":pnl/(q*t["unit_risk"]),"equity":cash})
    return {"capital":CAPITAL,"ending":cash,"return_pct":100*(cash/CAPITAL-1),
      "drawdown_pct":100*dd,"skipped":skipped,"trades":trades}

def independent(data,signals,start,end):
    r=[];distance=[]
    for c in signals:
        at=c["at"]
        if at<start or at+HOLD>end:continue
        t=trade_path(data[c["symbol"]],at,c["stop"],FEE,SLIP)
        if t is None:continue
        r.append(t["unit_pnl"]/t["unit_risk"]);distance.append((t["entry"]-t["stop"])/t["entry"])
    a=np.array(r)
    return {"n":len(r),"mean_r":float(a.mean()) if len(r) else None,
      "win_rate":float((a>0).mean()) if len(r) else None,
      "median_stop_pct":float(np.median(distance)*100) if len(r) else None}

def self_test():
    idx=pd.date_range(START,periods=900,freq="min")
    d=pd.DataFrame({"open":100.,"high":101.,"low":99.,"close":100.,"volume":1.},index=idx)
    x=features(d);assert x.index[0]==START+pd.Timedelta(minutes=15)
    assert x.volume.iloc[0]==15
    changed=d.copy();changed.loc[START+pd.Timedelta(minutes=15),"close"]=500
    assert features(changed).close.iloc[0]==x.close.iloc[0]
    # Both levels in same candle must settle at stop.
    d.iloc[0,d.columns.get_loc("high")]=120
    d.iloc[0,d.columns.get_loc("low")]=90
    t=trade_path(d,START,98.,FEE,SLIP)
    assert t["reason"]=="SL" and abs(t["unit_pnl"]/t["unit_risk"]+1)<1e-9
    print("V3 synthetic causal aggregation, cost and stop-first tests passed")

def main():
    self_test()
    out=Path("v3_research_output");out.mkdir(exist_ok=True)
    cache=Path(".orb_cache");cache.mkdir(exist_ok=True)
    data={};sources={}
    for sym in SYMBOLS:data[sym],sources[sym]=load(sym,START,END,cache)
    signals=make_signals(data)
    days=(END-START).days
    a=START+pd.Timedelta(days=int(.6*days));b=START+pd.Timedelta(days=int(.8*days))
    segments={"research":(START,a),"chronological_validation":(a,b),"chronological_final":(b,END)}
    report={"decision":"EXPLORATORY ONLY. No automatic promotion; new untouched data and forward PAPER required.",
      "period":[START.isoformat(),END.isoformat()],"sources":sources,"risk":RISK,"rr_net":3,
      "capital_hypothetical_usdt":CAPITAL,"hold_hours":12,"atr_mult":ATR_MULT,
      "notes":"Five fixed hypotheses; data previously used for ORB so final period is not fresh project-wide OOS. 15m closed bars; no futures. ATR is a common risk tool, not a strategy. ORB kept rejected and separate. Each strategy and segment independently reset; not a joint portfolio. 7-trade block bootstrap inherited.",
      "strategies":{}}
    rows=[]
    for name,candidates in signals.items():
        report["strategies"][name]={}
        for seg,(lo,hi) in segments.items():
            s={"independent":independent(data,candidates,lo,hi)}
            for label,cost,delay in (("base",1.,0),("cost_2x",2.,0),("delay_1m",1.,1)):
                run=simulate(data,candidates,lo,hi,cost,delay)
                s[label]=metrics(run)
                rows.extend({"strategy":name,"segment":seg,"variant":label,**t} for t in run["trades"])
            report["strategies"][name][seg]=s
    (out/"report.json").write_text(json.dumps(report,indent=2,allow_nan=False),encoding="utf-8")
    pd.DataFrame(rows).to_csv(out/"trades.csv",index=False)
    compact=[]
    for name,sections in report["strategies"].items():
        for seg,s in sections.items():
            compact.append({"strategy":name,"segment":seg,"n_independent":s["independent"]["n"],
             "mean_r_independent":s["independent"]["mean_r"],"n":s["base"]["n"],
             "return_pct":s["base"]["return_pct"],"pf":s["base"]["profit_factor"],
             "expectancy_r":s["base"]["expectancy_r"],"dd_pct":s["base"]["drawdown_pct"],
             "stress_return_pct":s["cost_2x"]["return_pct"]})
    print(json.dumps({"summary":compact,"decision":report["decision"]},indent=2,allow_nan=False))
if __name__=="__main__":main()
