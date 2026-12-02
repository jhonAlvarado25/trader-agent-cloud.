"""Trader Pro V2: public data observations, no real/paper order execution.
The ORB family failed research. All signals are research-only; no actionable orders.
"""
from __future__ import annotations
import argparse
import json
import math
import os
from pathlib import Path
from datetime import timedelta
import pandas as pd
import requests
from trader_pro_v2_orb import candles,evaluate,sessions,SYMBOLS,TZ,WINDOW,MINUTE

PUBLIC_API="https://data-api.binance.vision"
STATE=Path(".state/trader_pro_v2_notifications.json")
RISK_MAX=0.02
RR=3
STRATEGY_VERDICT="NO GO REAL: ORB-FVG original y variantes no aprobadas"
MAX_AGE=pd.Timedelta(minutes=2)
TEST_KEY="v2-connectivity-test-2026-12-01"

def read_state(path=STATE):
    if not path.exists(): return set()
    d=json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(d,list) or not all(isinstance(x,str) for x in d):
        raise ValueError("Invalid notification cache")
    return set(d)

def save_state(keys,path=STATE):
    path.parent.mkdir(parents=True,exist_ok=True)
    tmp=path.with_suffix(".tmp")
    tmp.write_text(json.dumps(sorted(keys)[-300:],ensure_ascii=False),encoding="utf-8")
    tmp.replace(path)

def send_message(text):
    token=os.getenv("TELEGRAM_BOT_TOKEN","").strip()
    chat=os.getenv("TELEGRAM_CHAT_ID","").strip()
    if not token or not chat: raise RuntimeError("Telegram secrets missing")
    try:
        r=requests.post(f"https://api.telegram.org/bot{token}/sendMessage",
                        json={"chat_id":chat,"text":text,"disable_web_page_preview":True},
                        timeout=(10,20))
        ok=r.status_code==200 and r.json().get("ok") is True
    except (requests.RequestException,ValueError,AttributeError):
        # Never include the exception URL: it contains the bot token.
        raise RuntimeError("Telegram delivery not confirmed") from None
    if not ok: raise RuntimeError("Telegram delivery not confirmed")

def once(key,message,keys,send=send_message,path=STATE):
    if key in keys: return False
    send(message)
    keys.add(key)
    save_state(keys,path)
    return True

def fetch_candles(symbol):
    r=requests.get(PUBLIC_API+"/api/v3/klines",
                   params={"symbol":symbol,"interval":"1m","limit":600},timeout=(8,15))
    r.raise_for_status()
    raw=r.json()
    if not isinstance(raw,list) or not raw: raise ValueError("No public data")
    cols=["open_time","open","high","low","close","volume","close_time","quote_volume","trades","taker_base","taker_quote","ignore"]
    d=pd.DataFrame(raw,columns=cols)
    for name in ("open_time","close_time"): d[name]=pd.to_datetime(d[name],unit="ms",utc=True)
    for name in ("open","high","low","close","volume"): d[name]=pd.to_numeric(d[name],errors="raise")
    return d

def inspect_market(raw,now):
    d=candles(raw,now)
    if len(d)<21: raise ValueError("Insufficient closed candles")
    latest=d.index[-1]+MINUTE
    if now-latest>MAX_AGE or latest>now: raise ValueError("Stale data")
    tail=d.tail(21)
    if not tail.index.equals(pd.date_range(tail.index[0],periods=21,freq="min")):
        raise ValueError("Gap in recent bars")
    if not all(math.isfinite(float(v)) and float(v)>0 for v in tail.close):
        raise ValueError("Invalid price")
    return d, float(tail.close.iloc[-1]),latest

def session_at(now):
    # Treat closing summary up to 45 minutes after each window.
    local=now.tz_convert(TZ)
    for day in (local.date(),local.date()-timedelta(days=1)):
        for s in sessions(day):
            if s<=now<s+WINDOW+pd.Timedelta(minutes=45): return s
    return None

def classify(result,now,s):
    if result["status"]=="SEÑAL EXPERIMENTAL":
        confirmed=pd.Timestamp(result["confirmed_at"])
        if now>=s+WINDOW or now-confirmed>MAX_AGE:
            return "Observación histórica/vencida · NO OPERAR"
        return "Patrón experimental reciente · NO OPERAR"
    return result["status"]+" · NO OPERAR"

def report(now,fetch=fetch_candles):
    s=session_at(now)
    rows=[]
    for symbol in SYMBOLS:
        try:
            # Evaluate against clock after receipt to avoid using an unclosed bar.
            d,price,latest=inspect_market(fetch(symbol),now)
            r=evaluate(d,s,now) if s is not None else {"status":"FUERA DE SESIÓN ORB"}
            status=classify(r,now,s) if s is not None else r["status"]
            rows.append({"symbol":symbol,"price":price,"last_closed":latest.isoformat(),
                         "status":status,"result":r})
        except Exception as e:
            # Only exception type; never print URLs or private data.
            rows.append({"symbol":symbol,"status":"DATOS NO DISPONIBLES · NO OPERAR","error":type(e).__name__})
    return s,rows

def status_message(now,s,rows,phase):
    heading="TRADER PRO V2 | "+phase
    lines=[heading,now.tz_convert(TZ).strftime("%Y-%m-%d %H:%M Colombia"),
           "Sesión "+s.tz_convert(TZ).strftime("%H:%M"),""]
    for r in rows:
        price=f" | cierre 1m {r['price']:.2f} USDT" if "price" in r else ""
        lines.append(r["symbol"]+price+" | "+r["status"])
    lines.extend(["",STRATEGY_VERDICT,"Riesgo máximo de referencia 2%; objetivo 3R (no garantizado).",
                  "Sin instrucciones de compra: ninguna estrategia ORB está validada. No se abrieron órdenes."])
    return "\n".join(lines)

def monitor(now,keys,fetch=fetch_candles,send=send_message,path=STATE):
    s,rows=report(now,fetch)
    print(json.dumps({"time_utc":now.isoformat(),"session_utc":None if s is None else s.isoformat(),
                      "symbols":[{k:v for k,v in r.items() if k!="result"} for r in rows],
                      "verdict":STRATEGY_VERDICT},ensure_ascii=False))
    if s is None: return
    phase="APERTURA" if s+5*MINUTE<=now<s+WINDOW else "CIERRE" if now>=s+WINDOW else None
    if phase is None: return
    # At most one opening and closing status per session. If all data missing,
    # report the outage at close; do not turn missing data into a no-signal claim.
    if phase=="APERTURA" and not any("price" in x for x in rows): return
    key=f"{s.isoformat()}|{phase}"
    if once(key,status_message(now,s,rows,phase),keys,send,path):
        print("Telegram status delivery confirmed")
    # Experimental detections are deliberately not sent as trade candidates.

def main():
    p=argparse.ArgumentParser()
    p.add_argument("--test-telegram",action="store_true")
    a=p.parse_args()
    keys=read_state()
    if a.test_telegram:
        if once(TEST_KEY,"TRADER PRO V2 | PRUEBA DE CONEXIÓN\nMonitor público BTC/ETH configurado. Sesiones 07:00 y 18:00 Colombia. Riesgo máximo 2%; objetivo 3:1.\nModo investigación: ORB no aprobado. No es una señal, no hay orden real.",keys):
            print("Telegram test delivery confirmed")
        else: print("Telegram test already acknowledged")
        return
    monitor(pd.Timestamp.now(tz="UTC"),keys)
if __name__=="__main__": main()
