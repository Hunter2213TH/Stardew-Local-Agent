"""Persistent per-save knowledge; never authorizes a game input."""
from __future__ import annotations
import hashlib,json,time,os
from pathlib import Path
import agent
from memory import save_key

ACTIVE=None
ROOT=agent.DATA_DIR/"Knowledge"

def minutes(clock):return int(clock)//100*60+int(clock)%100

def date_number(s):
    seasons={"spring":0,"summer":1,"fall":2,"winter":3}
    return (int(s["year"])-1)*112+seasons.get(str(s["season"]).lower(),0)*28+int(s["day"])

class Knowledge:
    def __init__(self,s,root=None):
        self.key=save_key(s)
        self.path=Path(root or ROOT)/self.key/"knowledge.json"
        self.data={"version":1,"saveKey":self.key,"routes":{},"travel":{},"beds":[],"chests":{},"crops":{},"decisions":{},
            "projects":{},"recipes":{},"items":{},"outcomes":{},"daily":[],"last_observation":{},"agenda":{},"home_anchor":[],
            "retiring":{},"animal_history":{},"romance":{},"long_plan":{},"service_cooldowns":{},"atlas":{},"world_catalog":{},
            "blocked_tiles":{},"npc_notes":{},"object_knowledge":{},"future_plan":{},"water_failures":{},"npc_locations":{},
            "approach_history":{},"npc_responses":{},"route_blocks":{},"portal_arrivals":{},"entry_route_blocks":[],"entry_context":{},
            "progression":{},"farm_progress":{},"mine_progress":{},"quest_catalog":{},"quest_observed":{},"farm_blueprint":{},
            "project_director":{"goals":{},"active":None,"local":None,"history":[],"quests":{}},"sectors":{"active":None,"rows":{},
            "history":[]},"cognitive":{"day":{},"history":[],"storage":{},"lessons":[]},"strategy":{"mission":None,"history":[],
            "plan":{},"day":{},"services":{}}}
        self.dirty=False
        try:
            loaded=json.loads(self.path.read_text(encoding="utf-8"))
            if loaded.get("version")==1 and loaded.get("saveKey")==self.key:
                for k,v in self.data.items():
                    if k in loaded and type(loaded[k]) is type(v):self.data[k]=loaded[k]
                # Forward-compatible persisted ledgers and learned observations.
                for k,v in loaded.items():
                    if k not in self.data and isinstance(v,(dict,list,str,int,float,bool,type(None))):
                        self.data[k]=v
        except (OSError,ValueError,TypeError,AttributeError):pass
        # A game's last saved morning can precede the last experiment. Keep
        # layouts and routes as hints, discard unsaved daily decisions.
        self.rebase(s)
    def rebase(self,s):
        if not self.check(s):return
        old=self.data.get("last_observation")
        if isinstance(old,dict) and (old.get("date",0),old.get("time",0))>(date_number(s),s["time"]):
            self.data["decisions"]={}
            self.data["agenda"]={}
            self.data["service_cooldowns"]={}
            self.data["route_blocks"]={}
            for row in self.data.get("portal_evidence",{}).values():
                row.pop("uncertain_day",None)
            self.data["entry_route_blocks"]=[]
            self.data["entry_context"]={}
            self.data["approach_history"]={}
            self.data.setdefault("cognitive",{})["day"]={}
            self.data["strategy"]["mission"]=None
            self.data["project_director"]["local"]=None
            for row in self.data["project_director"]["goals"].values():
                if row.get("kind")=="path":
                    row.pop("done",None)
                    row.pop("placed",None)
            self.data.pop("mission_runtime",None)
            self.data.pop("v2_runtime",None)
            self.data.pop("task_v21",None)
            self.data.pop("craft_v21",None)
            self.data.pop("predictive_v22",None)
            self.data["strategy"]["day"]={}
            self.data["strategy"]["plan"]={}
            self.data["sectors"]={"active":None,"rows":{},"history":[]}
            self.dirty=True
    def check(self,s):return save_key(s)==self.key
    def flush(self,s=None):
        if s is not None and self.check(s):
            self.data["last_observation"]={"date":date_number(s),"time":s["time"]}
            self.dirty=True
        if not self.dirty:return
        agent.write_request(self.path,self.data)
        self.dirty=False
    def record_segment(self,s,path):
        if not self.check(s) or len(path)<2:return
        loc=s["location"]
        rows=self.data["routes"].setdefault(loc,{})
        for a,b in zip(path,path[1:]):
            if abs(a[0]-b[0])+abs(a[1]-b[1])!=1:continue
            for u,v in ((a,b),(b,a)):
                key=f"{u[0]},{u[1]}>{v[0]},{v[1]}"
                rows[key]=min(100,int(rows.get(key,0))+1)
        if len(rows)>5000:
            self.data["routes"][loc]=dict(sorted(rows.items(),key=lambda x:-x[1])[:4000])
        self.dirty=True
    def familiarity(self,s):
        if not self.check(s):return {}
        out={}
        for k,n in self.data["routes"].get(s["location"],{}).items():
            try:
                u,v=k.split(">")
                a=tuple(map(int,u.split(",")))
                b=tuple(map(int,v.split(",")))
                if len(a)==len(b)==2 and isinstance(n,int):out[a,b]=n
            except (ValueError,TypeError):continue
        return out
    def record_cross(self,before,after):
        if not self.check(before) or not self.check(after) or before["location"]==after["location"]:return
        import travel_timing
        observed=travel_timing.remember(self,before,after)
        if observed is None:return
        delta=observed["game_minutes"]
        if 0<=delta<=180:
            key=before["location"]+">"+after["location"]
            vals=self.data["travel"].setdefault(key,[])
            vals.append(max(10,delta))
            del vals[:-8]
            self.dirty=True
    def record_portal(self,before,after):
        if not self.check(before) or not self.check(after) or before["location"]==after["location"]:return
        from navigation import tile_of
        edge=before["location"]+">"+after["location"]
        vals=self.data["portal_arrivals"].setdefault(edge,[])
        vals.append(list(tile_of(after)))
        del vals[:-8]
        self.data["entry_context"]={"entry":before["location"],"location":after["location"],"date":date_number(after)}
        self.dirty=True
    def eta(self,route):
        if not route:return 120
        return sum(max(self.data["travel"].get(a+">"+b,[30])) for a,b in zip(route,route[1:]))
    def capture_behavior(self,b,s):
        if not self.check(s):return
        self.data["crops"]={f"{x},{y}":v for (x,y),v in b.crops.items()}
        self.data["projects"]=dict(b.projects)
        for item in s.get("inventory",[]):
            if isinstance(item,dict) and isinstance(item.get("id"),str):
                self.data["items"][item["id"]]={"name":item.get("name"),"last_count":item.get("count",0),"date":date_number(s)}
        for r in (s.get("estate") or {}).get("recipes",[]):
            if isinstance(r,dict) and isinstance(r.get("name"),str):
                self.data["recipes"][r["name"]]={k:v for k,v in r.items() if k!="craftable"}
        for rows,cap in ((self.data["items"],512),(self.data["recipes"],256)):
            while len(rows)>cap:rows.pop(next(iter(rows)))
        for a in (s.get("daily") or {}).get("animals",[]):
            if isinstance(a,dict) and a.get("id"):
                self.data["animal_history"][str(a["id"])]={**a,"observed_date":date_number(s)}
        self.data["daily"]=list(b.day_history)[-7:]
        self.dirty=True
    def restore_behavior(self,b):
        for k,v in self.data["crops"].items():
            try:
                x,y=map(int,k.split(","))
                b.crops[x,y]=v
            except (ValueError,TypeError):continue
        b.projects.update(self.data["projects"])
        b.day_history.extend(self.data["daily"][-7:])
    def signature(self,s,opts):
        # Only same live choices, same resource/time bands and same season.
        # Spending, gifts, quests and crafting are deliberately never replayed.
        d={"loc":s["location"],"season":s["season"],"time":minutes(s["time"])//60,
           "energy":int(s["energy"])//30,"gold":s["money"]//100,
           "inventory":sorted((i.get("id",""),i.get("count",0)) for i in s.get("inventory",[]) if isinstance(i,dict)),
           "options":sorted((o.id,o.kind,o.objective,json.dumps(o.data,sort_keys=True)) for o in opts)}
        return hashlib.sha256(json.dumps(d,sort_keys=True).encode()).hexdigest()
    def recall(self,s,opts):
        row=self.data["decisions"].get(self.signature(s,opts))
        if not isinstance(row,dict):return None
        return next((o for o in opts if o.id==row.get("id") and o.kind in ("farm","layout","approach","travel") and o.family in ("crops","rest")),None)
    def learn(self,s,opts,o,productive,outcome):
        # Long-term outcome counts, not authorization or model weight changes.
        k=o.objective or o.id
        row=self.data["outcomes"].setdefault(k,{"confirmed":0,"not_confirmed":0})
        row["confirmed" if productive or outcome=="confirmed" else "not_confirmed"]+=1
        row.update(last_result=outcome,last_date=date_number(s))
        while len(self.data["outcomes"])>256:self.data["outcomes"].pop(next(iter(self.data["outcomes"])))
        self.dirty=True
        if o.kind not in ("farm","layout","approach","travel") or o.family not in ("crops","rest"):return
        if not productive and not (o.kind in ("approach","travel") and outcome=="confirmed"):return
        key=self.signature(s,opts)
        self.data["decisions"][key]={"id":o.id,"date":date_number(s)}
        if len(self.data["decisions"])>256:
            self.data["decisions"].pop(next(iter(self.data["decisions"])))
        self.dirty=True

def route_familiarity(s):
    return ACTIVE.familiarity(s) if ACTIVE is not None else {}
