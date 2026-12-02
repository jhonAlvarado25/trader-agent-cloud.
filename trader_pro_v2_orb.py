"""Experimental ORB/FVG scanner and historical PAPER replay, no order execution."""
from datetime import timedelta
from zoneinfo import ZoneInfo
import math
import pandas as pd

TZ = ZoneInfo("America/Bogota")
HOURS = (7, 18)
SYMBOLS = ("BTCUSDT", "ETHUSDT")
FEE = 0.001
SLIP = 0.0002
RR = 3.0
MINUTE = pd.Timedelta(minutes=1)
WINDOW = pd.Timedelta(hours=2)
HOLD = pd.Timedelta(hours=4)

def sessions(day):
    local = pd.Timestamp(day).date()
    return [pd.Timestamp(year=local.year, month=local.month, day=local.day,
                         hour=h, tz=TZ).tz_convert("UTC") for h in HOURS]

def candles(df, now):
    d = df.copy()
    d["open_time"] = pd.to_datetime(d["open_time"], utc=True)
    d["close_time"] = pd.to_datetime(d["close_time"], utc=True)
    now = pd.Timestamp(now)
    if now.tzinfo is None:
        raise ValueError("UTC-aware timestamp required")
    d = d[(d.close_time < now) & (d.open_time + MINUTE <= now)]
    if d.open_time.duplicated().any():
        raise ValueError("Duplicate candle")
    d = d.sort_values("open_time").set_index("open_time")
    for col in ("open","high","low","close"):
        d[col] = pd.to_numeric(d[col], errors="raise")
    return d

def levels(entry, stop):
    """Target with net 3R, assuming the specified entry and exit costs."""
    if not all(math.isfinite(v) and v > 0 for v in (entry, stop)) or stop >= entry:
        raise ValueError("Invalid levels")
    paid = entry * (1+SLIP) * (1+FEE)
    proceeds_stop = stop * (1-SLIP) * (1-FEE)
    risk = paid - proceeds_stop
    target = (paid + RR*risk) / ((1-SLIP)*(1-FEE))
    return dict(entry=entry, stop=stop, target=target, unit_risk=risk, net_rr=RR)

def evaluate(d, start, now):
    """Evaluate only completed 1m candles. At most the first LONG signal per session."""
    start, now = pd.Timestamp(start), pd.Timestamp(now)
    end = start + WINDOW
    out = dict(session=start.tz_convert(TZ).isoformat(), status="ESPERANDO VELA")
    if now < start + 5*MINUTE:
        return out
    last = min(now.floor("min"), end)
    expected = pd.date_range(start, last-MINUTE, freq="min")
    if not expected.isin(d.index).all():
        return dict(out, status="DATOS INCOMPLETOS")
    sample = d.loc[expected]
    for r in sample.itertuples():
        if not all(math.isfinite(v) and v>0 for v in (r.open,r.high,r.low,r.close)) or not r.low<=min(r.open,r.close)<=max(r.open,r.close)<=r.high:
            return dict(out,status="DATOS INVÁLIDOS")
    hi, lo = float(sample.iloc[:5].high.max()), float(sample.iloc[:5].low.min())
    out.update(range_high=hi, range_low=lo, status="BUSCANDO RUPTURA + FVG")
    if hi <= lo:
        return dict(out,status="RANGO SIN AMPLITUD")
    gap = None
    touched = False
    for i in range(5,len(sample)):
        row=sample.iloc[i]
        if gap is not None:
            lower, upper = gap
            if row.low <= hi:
                gap=None
                touched=False
                continue
            if row.low <= upper and row.high >= lower:
                touched=True
            if touched and row.close > upper and row.close > row.open:
                confirm=sample.index[i]+MINUTE
                if confirm >= end:
                    break
                lv=levels(float(row.close),hi)
                return dict(out, **lv, status="SEÑAL EXPERIMENTAL", 
                            gap_low=lower,gap_high=upper,confirmed_at=confirm.isoformat())
        # Three consecutive post-range candles; middle or last closes above range.
        if gap is None and i>=7:
            a,b,c=sample.iloc[i-2],sample.iloc[i-1],row
            if b.close>b.open and b.close>hi and c.close>hi and c.low>a.high and c.low>hi:
                gap=(float(a.high),float(c.low))
                touched=False
                out.update(status="ESPERANDO RETROCESO",gap_low=gap[0],gap_high=gap[1])
    if now>=end:
        out["status"]="SESIÓN CERRADA SIN SEÑAL"
    return out

def current_sessions(df, now):
    now=pd.Timestamp(now)
    d=candles(df,now)
    return [evaluate(d,s,now) for s in sessions(now.tz_convert(TZ).date())]

def replay(df, now, days=7):
    """Independent historical signals; next-minute open, conservative SL-first, 4h timeout.
    Not a combined portfolio or a validation of profitability."""
    now=pd.Timestamp(now)
    d=candles(df,now)
    local_day=now.tz_convert(TZ).date()
    results=[]
    for offset in range(days,0,-1):
        for s in sessions(local_day-timedelta(days=offset)):
            out=evaluate(d,s,s+WINDOW)
            if out["status"]!="SEÑAL EXPERIMENTAL":
                results.append(out)
                continue
            entry_at=pd.Timestamp(out["confirmed_at"])
            times=pd.date_range(entry_at,entry_at+HOLD-MINUTE,freq="min")
            if not times.isin(d.index).all():
                results.append(dict(out,status="DATOS INCOMPLETOS PARA SALIDA"))
                continue
            bars=d.loc[times]
            entry=float(bars.iloc[0].open)
            if entry <= out["stop"]:
                results.append(dict(out,status="APERTURA INVÁLIDA"))
                continue
            lv=levels(entry,out["stop"])
            exit_price=float(bars.iloc[-1].close)
            reason="TIEMPO"
            for b in bars.itertuples():
                if b.low<=lv["stop"]:
                    exit_price=min(lv["stop"],b.open)
                    reason="STOP"
                    break
                if b.high>=lv["target"]:
                    exit_price=lv["target"]
                    reason="TP"
                    break
            net=exit_price*(1-SLIP)*(1-FEE)-entry*(1+SLIP)*(1+FEE)
            results.append(dict(out,**{"entry":entry,"target":lv["target"],"unit_risk":lv["unit_risk"]},
                                status="SIMULADA",exit_reason=reason,net_r=net/lv["unit_risk"]))
    return results
