"""CPU executive: concise situation packets, HUD status, distinct skills.
LLM can select supplied options; it never writes or runs executable skills."""
from dataclasses import asdict
from collections import Counter
import json,time
import agent

HUD=agent.DATA_DIR/"agent_hud.json"

PHASES={"ACTIVE","STANDBY","LEADING","THINKING","LEARNING"}
def status(s,run,goal,reason="",target="",task=""):
    if not run or not s.get("session"):return
    import autonomy_context as ac
    phase=goal.upper() if str(goal).upper() in PHASES else "THINKING" if str(goal).startswith("Thinking:") else "ACTIVE"
    skill=reason if str(goal).upper() in PHASES else str(goal).split(":",1)[0]
    skill="".join(c for c in str(skill).upper() if c.isascii() and (c.isalnum() or c in " _-"))[:24]
    lease=ac.ACTIVE
    if lease is not None and getattr(lease,"run",None)==run:
        lease.hud_state=(phase,skill)
        lease.hud_detail=(target,task)
    publish(s,run,phase,skill,target,task)

def publish(s,run,phase,skill="",target="",task=""):
    import inference
    if not run or not s.get("session"):return
    try:
        agent.write_request(HUD,{"session":s["session"],"run":run,"expiresAt":agent.unix_ms()+5000,
                    "phase":phase if phase in PHASES else "STANDBY","skill":skill[:24],
                    "target":str(target)[:42],"task":str(task)[:65],"learning":inference.learning_active()})
    except (OSError,ValueError):pass

def sense_summary(s):
    p=s.get("perception") or {}
    if p.get("location")!=s.get("location") or p.get("available") is not True or agent.unix_ms()-p.get("sampledAt",0)>2000:return []
    rows=[x for x in p.get("objects",[]) if isinstance(x,dict) and x.get("kind") not in ("scenery","unknown")]
    # Closest and actionable only. Actual perception exists separately for CPU.
    rows.sort(key=lambda x:((x.get("x",0)-s.get("tileX",0))**2+(x.get("y",0)-s.get("tileY",0))**2))
    return [{k:x.get(k) for k in ("x","y","kind","name","action","tool","income","constraint") if x.get(k) is not None} for x in rows[:10]]

def packet(data,s,scope):
    """Reduce repeated map/world data; keep every offered action & relevant cost."""
    if not s.get("modularVersion"):return data
    out=dict(data)
    g=dict(out.get("game",{}))
    raw=g.get("inventory",[])
    if isinstance(raw,list):
        g["inventory"]=[{k:i[k] for k in ("id","name","count","kind") if k in i} for i in raw if isinstance(i,dict)][:36]
    if scope not in ("dialogue","relationship","dialogue_or_project"):
        g["relationships"]=g.get("relationships",[])[:8]
    out["game"]=g
    out["nearby"]=sense_summary(s)
    out["inventory_space"]={k:(s.get("estate") or {}).get(k) for k in ("capacity","emptySlots")}
    b=out.get("behavior_memory")
    if isinstance(b,dict):
        out["behavior_memory"]={k:b.get(k) for k in ("active_goal","verified_productive_progress_today","consecutive_movement",
            "recent_results","travel_edge_retry","essential_route_retry","low_value_streak")}
    if scope=="dialogue":
        # Question/options carry the exact live text and IDs; unrelated maps,
        # crafting recipes and old project history slow the small model.
        out={k:out[k] for k in ("game","scope","starter_playbook","choices","recent_outcomes","shared_plan") if k in out}
        out["game"]={k:g.get(k) for k in ("date","time","location","relationships")}
        if isinstance(out.get("shared_plan"),dict):out["shared_plan"]={k:out["shared_plan"].get(k) for k in ("today_goal","multi_day","clues")}
    return out

def skill_name(o):
    return {"travel":"Navigation","recover":"Navigation recovery","approach":"Navigation","explore":"Navigation","farm":"Farming",
        "refill_water":"Farming","estate":"Inventory","eat":"Energy","sleep":"Daily life","fish":"Fishing",
        "loot":"Collection","answer":"Social UI","buy":"Economy","wait":"Review","mine_move":"Mine navigation","mine_native":"Mine safety"}.get(o.kind,"Interaction")

def describe_option(o,s):
    d=o.data
    target=d.get("goal") or d.get("npc") or d.get("recipe") or d.get("target") or d.get("tile") or s.get("location","")
    task=d.get("name") or d.get("action") or o.objective or o.kind
    if o.kind=="wait":task="Recheck live opportunities"
    return str(target)[:42],str(task)[:65]
