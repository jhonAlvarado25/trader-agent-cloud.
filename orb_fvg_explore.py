"""Second-stage exploratory research. No orders, credentials, or production changes."""
import json
from pathlib import Path
import numpy as np
import pandas as pd
from orb_fvg_research import load,candidates,portfolio,metrics,path_trade,utc,FEE,SLIP,MINUTE,HOLD,WINDOW,SYMBOLS

# All of this interval is treated as exploration because the baseline was already examined.
START=utc("2025-11-01")
END=utc("2026-11-01")
TRAIN_END=START+pd.Timedelta(days=int((END-START).days*.6))
CAPITAL=250.
# Fixed hypotheses, not parameter sweep. No selection on prior holdout.
VARIANTS=("baseline","trend_15m","distance_3x_cost","trend_and_distance")

def context(d):
    # Right-labeled bins: at 12:15 only the 12:00--12:14 closed bars are available.
    close=d.close.resample("15min",label="right",closed="left").last()
    return pd.DataFrame({"close":close,"ema20":close.ewm(span=20,adjust=False,min_periods=20).mean(),
                         "ema50":close.ewm(span=50,adjust=False,min_periods=50).mean()})

def eligible(c,data,ctx,variant):
    at=c["entry_at"]; sym=c["symbol"]; d=data[sym]
    # Use the prior completed 1m close, not the next open, to filter.
    entry=float(d.loc[at-MINUTE,"close"])
    stop=c["stop"]; distance=(entry-stop)/entry
    info=ctx[sym].loc[:at].iloc[-1] if len(ctx[sym].loc[:at]) else None
    trend=bool(info is not None and info["close"]>info.ema20>info.ema50)
    distance_ok=distance>=3*2*(FEE+SLIP)
    return variant=="baseline" or (variant=="trend_15m" and trend) or (variant=="distance_3x_cost" and distance_ok) or (variant=="trend_and_distance" and trend and distance_ok)

def diagnose(data,signals):
    # Independent signal outcomes; never present as portfolio PnL.
    rows=[]
    for c in signals:
        t=path_trade(data[c["symbol"]],c["entry_at"],c["stop"],FEE,SLIP)
        if t is None: continue
        rows.append({"r":t["unit_pnl"]/t["unit_risk"],"exit":t["reason"],"stop_distance":(t["entry"]-t["stop"])/t["entry"]})
    if not rows:return {"n":0}
    x=pd.DataFrame(rows)
    return {"n":len(x),"mean_r":float(x.r.mean()),"win_rate":float((x.r>0).mean()),
            "exit_counts":{str(k):int(v) for k,v in x.exit.value_counts().items()},
            "median_stop_distance_pct":float(x.stop_distance.median()*100)}

def main():
    out=Path("orb_exploration_output");out.mkdir(exist_ok=True)
    cache=Path(".orb_cache");cache.mkdir(exist_ok=True)
    data={};sources={}
    for sym in SYMBOLS:
        data[sym],sources[sym]=load(sym,START,TRAIN_END,cache)
    signals=candidates(data,START,TRAIN_END)
    ctx={s:context(d) for s,d in data.items()}
    report={"purpose":"Exploratory only; prior annual holdout already observed, not a new validation.",
            "start":START.isoformat(),"end_exclusive":TRAIN_END.isoformat(),
            "sources":sources,"risk_fraction":.02,"target_net_r":3,"variants":{}}
    rows=[]
    for v in VARIANTS:
        subset=[c for c in signals if eligible(c,data,ctx,v)]
        base=portfolio(data,subset,START,TRAIN_END,CAPITAL)
        stress=portfolio(data,subset,START,TRAIN_END,CAPITAL,2.)
        report["variants"][v]={"independent_signals":diagnose(data,subset),
                                "portfolio":metrics(base),"cost_2x":metrics(stress)}
        rows.extend({"variant":v,**t} for t in base["trades"])
    report["decision"]="EXPLORATION ONLY. No variant is approved. Freeze a candidate before new independent data and forward PAPER."
    (out/"report.json").write_text(json.dumps(report,indent=2,allow_nan=False))
    pd.DataFrame(rows).to_csv(out/"trades.csv",index=False)
    print(json.dumps({"variants":report["variants"],"decision":report["decision"]},indent=2,allow_nan=False))
if __name__=="__main__":main()
