"""Evidence-bounded learning of adjustable CPU preferences, never executable code."""
import json,time,threading,hashlib,sqlite3,contextlib
from collections import Counter
LIMITS={"route_caution":8,"local_work":8,"storage_priority":8,"sale_priority":8,"crop_priority":6}
_cache={}
_at=float("-inf")
_cache_db=None
_cache_lock=threading.Lock()
_review_lock=threading.Lock()
def schema(c):
    c.execute("CREATE TABLE IF NOT EXISTS routine_weights(name TEXT PRIMARY KEY,value INTEGER NOT NULL,evidence TEXT NOT NULL,updated TEXT NOT NULL)")
def allowed(summary):
    i=summary["issues"]
    o=summary["outcomes"]
    e=summary["events"]
    out=set()
    if i.get("route",0):out|={"route_caution","local_work"}
    if i.get("idle",0):out.add("local_work")
    if i.get("inventory",0) or o.get("storage:blocked",0) or o.get("storage:unconfirmed",0):out.add("storage_priority")
    if o.get("income:confirmed",0) or o.get("shipping_pending_confirmed",0):out.add("sale_priority")
    if o.get("crops:confirmed",0) or o.get("crops:complete",0):out.add("crop_priority")
    if e.get("phase_error",0) or o.get("clearing:confirmed",0):out.add("local_work")
    return out
def aggregate(rows):
    total={k:Counter() for k in ("issues","outcomes","events","actions")}
    for raw in rows:
        try:
            data=json.loads(raw)
            for k in total:
                values=data.get(k,{})
                if isinstance(values,dict):total[k].update({a:min(100000,b) for a,b in values.items() if isinstance(a,str) and type(b) is int and b>=0})
        except (TypeError,ValueError,AttributeError):continue
    return {k:dict(c) for k,c in total.items()}
def validate(proposed,evidence):
    if not isinstance(proposed,dict) or set(proposed)!={"weights","reason"} or not isinstance(proposed.get("weights"),
        dict) or not isinstance(proposed.get("reason"),str) or len(proposed["reason"])>250:return None
    eligible=allowed(evidence)
    w=proposed["weights"]
    if len(w)>len(LIMITS) or any(k not in eligible or type(v) is not int or not 0<=v<=LIMITS[k] for k,v in w.items()):return None
    return w
def weights():
    import learning
    global _cache,_at,_cache_db
    with _cache_lock:
        db=learning.DB.resolve()
        if db != _cache_db:
            _cache={}
            _at=float("-inf")
            _cache_db=db
        if time.monotonic()-_at<8 and db.is_file():return dict(_cache)
        try:
            if db.is_file():
                with contextlib.closing(sqlite3.connect(db.as_uri()+"?mode=ro",uri=True,timeout=.05)) as c:
                    _cache={k:v for k,v in c.execute("SELECT name,value FROM routine_weights") if k in LIMITS and type(v) is int and 0<=v<=LIMITS[k]}
            else:_cache={}
        except (OSError,ValueError,sqlite3.Error):pass
        _at=time.monotonic()
        return dict(_cache)
def bias(kind,family,action,w):
    # Never modify input authorization, sleeping, combat, menu or reserves.
    out=0
    if kind=="travel" and family!="rest":out-=w.get("route_caution",0)
    if kind in ("life","farm","estate") and family not in ("rest","resources","exploration","mining"):out+=w.get("local_work",0)
    if family=="storage":out+=w.get("storage_priority",0)
    if family=="income":out+=w.get("sale_priority",0)
    if family=="crops" and kind=="farm":out+=w.get("crop_priority",0)
    return max(-8,min(12,out))
def review(request_model,can_commit=lambda:True):
    if not _review_lock.acquire(blocking=False):
        return False
    try:
        return _review(request_model,can_commit)
    finally:
        _review_lock.release()

def _review(request_model,can_commit):
    import learning,brain,urllib.request,inference
    learning.setup()
    with learning.connect() as c:
        rows=c.execute("SELECT summary FROM log_experience ORDER BY updated DESC LIMIT 16").fetchall()
        summary=aggregate([r[0] for r in rows])
        key=hashlib.sha256(json.dumps(summary,sort_keys=True).encode()).hexdigest()
        if not allowed(summary) or learning._get(c,"routine_review_digest")==key:return False
        retry=float(learning._get(c,"routine_review_retry","0"))
        if time.time()<retry:return False
    spec=brain.select("future_planning")
    req=urllib.request.Request("http://127.0.0.1:11434/api/chat",data=json.dumps(spec.adapt({
      "stream":False,"format":"json","options":{"num_predict":220,"temperature":.1},
      "messages":[{"role":"system","content":"Review aggregate game research outcomes and advisory knowledge. Propose only bounded integer preference weights from the supplied allowed keys; no scripts, commands, safety changes or inventory destruction. Zero means neutral. Only use actual evidence. Output JSON object with weights dictionary and a concise reason."},
                  {"role":"user","content":json.dumps({"observed":summary,"allowed_max":{k:LIMITS[k] for k in allowed(summary)},
            "current":weights(),"reference_notes":learning.retrieve_cards("recovery_plan")[:5]})}]
      })).encode(),headers={"Content-Type":"application/json"})
    try:
        data=json.loads(request_model(req)["message"]["content"])
        new=validate(data,summary)
    except inference.Cancelled:return False
    except (ValueError,TypeError,KeyError,OSError):new=None
    if not can_commit():return False
    if new is None:
        with learning.connect() as c:learning._set(c,"routine_review_retry",time.time()+180)
        return False
    with learning.connect() as c:
        c.execute("BEGIN IMMEDIATE")
        if learning._get(c,"routine_review_digest")==key or not can_commit():return False
        schema(c)
        for k,v in new.items():
            c.execute("INSERT OR REPLACE INTO routine_weights VALUES(?,?,?,?)",(k,v,key,learning.stamp()))
        learning._set(c,"routine_review_digest",key)
    global _at
    with _cache_lock:_at=float("-inf")
    # Separate human-readable audit trail in Documents. Memory remains SQLite.
    try:
        import logpaths,agent
        p=logpaths.research_root()/"LearningPolicy.txt"
        p.parent.mkdir(parents=True,exist_ok=True)
        live=agent.read_state() or {}
        with p.open("a",encoding="utf-8") as f:
            f.write(json.dumps({"wall_time":learning.stamp(),"game_year":live.get("year"),"game_season":live.get("season"),
                "game_day":live.get("day"),"game_time":live.get("time"),"changes":new,"evidence":summary,"reason":data["reason"][:250]},
                ensure_ascii=False)+"\n")
    except (OSError,ValueError,TypeError):pass
    print("LEARNING POLICY: applied bounded CPU preferences",new,flush=True)
    return True
