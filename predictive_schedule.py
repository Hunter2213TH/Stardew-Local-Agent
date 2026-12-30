"""Speculative plan lane. Only proposes eligible *objectives*; never executes
an action or mutates the game or profile from the worker thread."""
from __future__ import annotations
import game_data,strategy,error_memory,task_director
import queue,threading,time,json,urllib.request
import audit,brain,cognitive,inference,knowledge,life

MAX_REVIEWS=5
TTL=90
def enabled(s):return s.get("nativeTaskVersion")==1
def clock(s):return knowledge.minutes(s["time"])
def ident(o):return o.objective or o.id
def state(s,p):
    r=p.data.setdefault("predictive_v22",{})
    if r.get("date")!=life.date_key(s) or r.get("session")!=s.get("session"):
        r.clear()
        r.update(date=life.date_key(s),session=s.get("session"),queue=[],planned_count=0,fulfilled=[],reviews=0,last=-999,expires=-1)
        p.dirty=True
    return r
def eligible(s,p,raw,permitted):
    # Reuse actual capability, route, money, time and inventory guards which
    # build the current options. Never enqueue invisible LLM invented actions.
    director_state=task_director.state
    from mission_engine import state as vstate
    from mission_runtime import allowed as runtime_allowed
    d=director_state(s,p)
    v=vstate(s,p)
    ids={o.id for o in permitted}
    return [o for o in cognitive.allowed_options(s,p,raw)
            if o.id in ids and o.kind not in ("wait","sleep","eat") and not cognitive.night_option(o)
            and runtime_allowed(s,p,o) and clock(s)>=max(d["deferred"].get(ident(o),-1),v["cooldowns"].get(ident(o),-1))]
def priority(s,p,o):
    if not enabled(s):return 0
    r=state(s,p)
    ids=r["queue"]
    return max(0,18-ids.index(ident(o))*3) if clock(s)<r["expires"] and ident(o) in ids else 0
def trigger(s,p,rows):
    director_state=task_director.state
    r=state(s,p)
    d=director_state(s,p)
    a=d.get("active") or {}
    if not rows or cognitive.night_locked(s,p) or s["time"]>=2030 or s["energy"]<=18:return None
    if r["reviews"]>=MAX_REVIEWS or clock(s)-r["last"]<40:return None
    goals=set(ident(o) for o in rows)
    current=a.get("id")
    live_queue=[g for g in r["queue"] if g in goals and g!=current and clock(s)<r["expires"]]
    limit=6 if a.get("family")=="clearing" else 3
    near_complete=a.get("status")=="running" and a.get("effects",0)>=max(1,round(limit*.8))
    if r.get("planned_count",0)>0 and len(r.get("fulfilled",[]))/r["planned_count"]>=.8:return "80 percent of queued objectives completed"
    if near_complete:return "active block near completion"
    if s.get("coordinationVersion")==1 and d.get("wait_at") is not None and len(live_queue)<=2:return "idle recovery with fresh eligible work"
    if len(live_queue)<=2 and (a.get("status")=="running" or d["reviews"]>0):return "few validated future goals"
    if a.get("status") in ("batch_done","blocked"):return "work block finished"
    return None

def merge_valid(r,valid,current,now):
    prior=[x for x in r["queue"] if x in current and now<r["expires"]]
    merged=list(dict.fromkeys(valid+prior))[:5]
    if valid:
        r.update(queue=merged,planned_count=len(merged),fulfilled=[],expires=now+TTL)
    else:
        # A stale or empty response cannot discard still valid plans or extend expiry.
        r["queue"]=prior

class Planner:
    def __init__(self,fetch=None):
        self.fetch=fetch or inference.background_fetch
        self.results=queue.Queue(maxsize=1)
        self.worker=None
        self.closed=False
    def close(self):
        self.closed=True
    def update(self,s,p,raw,permitted):
        if not enabled(s) or self.closed:return
        rows=eligible(s,p,raw,permitted)
        r=state(s,p)
        current={ident(o) for o in rows}
        try:result=self.results.get_nowait()
        except queue.Empty:result=None
        if result is not None:
            tag,order,err,latency=result
            if tag[:2]!=(r["date"],r["session"]) or clock(s)-tag[2]>TTL:
                audit.emit("predictive_discard",s,{"reason":"date/session/age changed"},action="planning",outcome="stale")
            elif err:
                if "Foreground takes priority" in err or "Cancelled" in err:
                    # Cancelled background plans are not failed gameplay work.
                    r["reviews"]=max(0,r["reviews"]-1)
                audit.emit("predictive_plan",s,{"error":err,"latency_s":latency},action="planning",outcome="fallback")
            else:
                valid=[x for x in order if x in current]
                if s.get("coordinationVersion")==1:
                    merge_valid(r,valid,current,clock(s))
                else:r.update(queue=valid,planned_count=len(valid),fulfilled=[],expires=clock(s)+TTL)
                p.dirty=True
                audit.emit("predictive_plan",s,{"proposed":order,"validated":valid,"rejected":[x for x in order if x not in current],"latency_s":latency},action="planning",outcome="validated")
        if self.worker and self.worker.is_alive():return
        why=trigger(s,p,rows)
        if not why or not inference.background_allowed():return
        # Immutable compact input. Choose at most 12 currently valid objectives.
        options={}
        current_id=(task_director.state(s,p).get("active") or {}).get("id")
        for o in sorted(rows,key=lambda x:x.score,reverse=True):
            if ident(o)==current_id:continue
            if ident(o) not in options:options[ident(o)]={"id":ident(o),"family":o.family,"description":o.why[:120]}
            if len(options)>=12:break
        if not options:return
        tag=(r["date"],r["session"],clock(s))
        context={"time":s["time"],"location":s["location"],"energy":s["energy"],"gold":s["money"],"available":list(options.values()),"trigger":why}
        context["structured_data"]=game_data.context(s,raw)
        if s.get("coordinationVersion")==1:
            context["dependencies"]=strategy.dependencies(s,p)["chain"]
            context["recent_failure_evidence"]=error_memory.lessons(p)
        schema={"type":"object","properties":{"queue":{"type":"array","items":{"type":"string","enum":list(options)},"maxItems":5}},"required":["queue"]}
        spec=brain.select("cognitive_review")
        payload=spec.adapt({"model":spec.model,"stream":False,"format":schema,"options":{"temperature":.15,"num_predict":128},
              "messages":[{"role":"system","content":"Schedule up to five useful next objectives from the allowed IDs. Return only JSON queue. Work currently executing is not cancelled. Prioritize crop/farm upkeep, useful income and diversity. Do not invent game actions or prerequisites."},
                                            {"role":"user","content":json.dumps(context,ensure_ascii=False)}]})
        # One local inference lane shared with learning and foreground. No game access in this thread.
        def work():
            start=time.monotonic()
            err=None
            order=[]
            try:
                req=urllib.request.Request("http://127.0.0.1:11434/api/chat",data=json.dumps(payload).encode(),headers={"Content-Type":"application/json"})
                v=json.loads(self.fetch(req)["message"]["content"])
                if not isinstance(v,dict) or not isinstance(v.get("queue"),list):raise ValueError("Invalid queue")
                order=list(dict.fromkeys(x for x in v["queue"] if isinstance(x,str) and x in options))[:5]
            except Exception as exc:err=str(exc)[:180]
            if not self.closed:
                try:self.results.put_nowait((tag,order,err,round(time.monotonic()-start,3)))
                except queue.Full:pass
        r["reviews"]+=1
        r["last"]=clock(s)
        p.dirty=True
        audit.emit("predictive_trigger",s,{"reason":why,"eligible":list(options),"current_task_preserved":True},action="planning",outcome="queued")
        self.worker=threading.Thread(target=work,name="predictive-plan",daemon=True)
        self.worker.start()

def completed(s,p,objective):
    if not enabled(s):return
    r=state(s,p)
    if objective in r["queue"]:
        r["queue"].remove(objective)
        r.setdefault("fulfilled",[]).append(objective)
        p.dirty=True
        audit.emit("predictive_objective_done",s,{"objective":objective,"remaining":r["queue"]},action=objective,outcome="verified_batch")
