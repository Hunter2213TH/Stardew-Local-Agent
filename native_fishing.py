"""V2.5: wait for verified native fishing outcome; never issue per-frame inputs."""
import time
import uuid
import agent
import audit
import autonomy_context as ac
from journey import date_key

PATH=agent.DATA_DIR/"native_fishing.json"

def request(lease,s,verb):
    ac.atomic(PATH,{"id":uuid.uuid4().hex,"run":lease.run,"session":lease.session,
                    "source":s["location"],"date":date_key(s),
                    "expiresAt":agent.unix_ms()+1500,"verb":verb})

def count(s):
    return sum(i.get("count",0) for i in s.get("inventory",[]) if isinstance(i,dict) and i.get("id"))

def observe(lease,s,timeout=90):
    initial=count(s)
    end=time.monotonic()+timeout
    resumed=False
    latest=s
    while time.monotonic()<end:
        latest=lease.state()
        if latest.get("location")!=s.get("location") or date_key(latest)!=date_key(s):
            return "unconfirmed"
        f=latest.get("fishing") or {}
        if f.get("controllerActive"):
            time.sleep(.15)
            continue
        if f.get("active"):
            if not resumed and (f.get("phase")=="idle" or f.get("phase")=="cancelled" and "context/lease" in str(f.get("reason"))):
                request(lease,latest,"resume")
                resumed=True
                time.sleep(.25)
                continue
            if f.get("phase") in ("unconfirmed","cancelled") and (resumed or "context/lease" not in str(f.get("reason"))):
                return "unconfirmed"
            time.sleep(.2)
            continue
        if latest.get("ready"):
            delta=count(latest)-initial
            audit.emit("fishing_result",latest,{"inventory_delta":delta,"native":True,
                       "phase":f.get("phase")},action="fish",
                       outcome="confirmed" if delta>0 else "observed",full=True)
            return "confirmed" if delta>0 else "observed"
        if latest.get("menu") and (latest.get("autoMenu") or {}).get("kind")!="fishing":
            return "observed"
        time.sleep(.15)
    request(lease,latest,"stop")
    audit.emit("fishing_result",latest,{"native":True,"reason":"timeout"},
               action="fish",outcome="unconfirmed")
    return "unconfirmed"
