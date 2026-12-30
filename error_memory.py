"""Per-save bounded diagnostic memory. Codes are data, not executable rules.
No inferred fact can bypass native validators."""
from __future__ import annotations
import audit,life,release

def classify(text):
    text=str(text).lower()
    if "permission mismatch" in text or "movement gate" in text or "lease" in text:return "authorization"
    if "bed entry pair" in text or "sleep prompt" in text or "bed stand" in text:return "bed_entry"
    if "could not center" in text or "player not centered" in text:return "centering"
    if "no verified" in text or "approach blocked" in text:return "route"
    if "capacity" in text or "container" in text:return "capacity"
    if "shop" in text:return "shop"
    return "other"

def note(s,p,objective,reason):
    code=classify(reason)
    key=s.get("location","")+"|"+objective[:100]+"|"+code
    rows=p.data.setdefault("error_memory_v23",{})
    old=rows.get(key,{})
    rows[key]={"code":code,"objective":objective[:100],"location":s.get("location"),"count":old.get("count",0)+1,
        "reason":reason[:180],"last_day":life.date_key(s),"last_time":s["time"],"writer":release.WRITER}
    if len(rows)>160:
        for k in list(rows)[:len(rows)-160]:rows.pop(k,None)
    p.dirty=True
    audit.emit("error_memory",s,rows[key],action=objective,outcome="observed")

def lessons(p):
    return sorted(p.data.get("error_memory_v23",{}).values(),key=lambda x:(x.get("last_day",""),x.get("last_time",0)),reverse=True)[:6]
