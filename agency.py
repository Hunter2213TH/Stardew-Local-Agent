"""Local goal memory and anti-loop arbitration. No keyboard or game writes."""
from __future__ import annotations
from collections import Counter, deque
from dataclasses import asdict
import life, journey
from farming import plots_from, eligible
from navigation import tile_of, manhattan, DIRECTIONS, NavigationStop
import release, progress_policy

DAILY_LIMITS={"resources":4,"exploration":4,"blueprint":1}
MOVEMENT={"travel","approach","explore","recover","mine_move"}

def family(o):
    return o.family or {"farm":"crops","layout":"crops","building_plan":"blueprint","travel":"exploration","explore":"exploration","wait":"rest","sleep":"rest"}.get(o.kind,"other")

def objective(o):
    return o.objective or o.id

def urgent(o):
    return family(o) in ("rest","combat") or (family(o)=="crops" and o.kind=="farm" and o.data.get("dry_or_ripe",0)>0) or o.kind=="refill_water" or o.id.startswith("quest:")

def route_edges(s):
    """Ordinary walking must not enter an unapproved warp/door/bed tile."""
    return {((t.tile[0]+dx,t.tile[1]+dy),t.tile) for t in journey.targets_from(s) for dx,dy in DIRECTIONS}

def reachable_distances(s,g,start,max_steps=10):
    blocked=route_edges(s)
    q=deque([start])
    distance={start:0}
    while q:
        t=q.popleft()
        if distance[t]>=max_steps:continue
        for dx,dy in DIRECTIONS:
            p=t[0]+dx,t[1]+dy
            if p not in distance and g.free(p) and (t,p) not in blocked:
                distance[p]=distance[t]+1
                q.append(p)
    return distance

def waypoint(s,g,target,max_steps=10):
    """A locally verified approach to a known target, never a guessed coordinate."""
    start=tile_of(s)
    if type(target[0]) is not int or type(target[1]) is not int:return None
    blocked=route_edges(s) | {((target[0]+dx,target[1]+dy),target) for dx,dy in DIRECTIONS}
    frontier=deque([(start,0)])
    seen={start}
    candidates=[]
    distance=lambda t:manhattan(t,target)
    before=distance(start)
    if s.get("missionVersion"):
        import atlas,knowledge,navengine
        goals={(target[0]+dx,target[1]+dy) for dx,dy in DIRECTIONS}
        if start in goals:return None
        result=navengine.planned(navengine.view_from(s,knowledge.ACTIVE),start,goals,blocked|atlas.failure_edges(s,knowledge.ACTIVE))
        if result:
            prefix=[start]
            for q in result[0][1:max_steps+1]:
                if not g.free(q) or (prefix[-1],q) in blocked:break
                prefix.append(q)
            if len(prefix)>1:return prefix[-1]
        # Never invent an alternative intermediate point for a known unreachable target.
        return None
    if s.get("betaVersion"):
        import atlas,knowledge
        goals=[(target[0]+dx,target[1]+dy) for dx,dy in DIRECTIONS]
        if start in goals:return None
        visits=atlas.approach_visits(s,knowledge.ACTIVE,target)
        return atlas.waypoint(s,g,start,goals,visits,blocked|atlas.failure_edges(s,knowledge.ACTIVE),knowledge.ACTIVE)
    while frontier:
        t,n=frontier.popleft()
        if t!=start and distance(t)<before:
            candidates.append((distance(t),n,t))
        if n>=max_steps:continue
        for dx,dy in DIRECTIONS:
            p=t[0]+dx,t[1]+dy
            if p not in seen and g.free(p) and (t,p) not in blocked:
                seen.add(p)
                frontier.append((p,n+1))
    return min(candidates)[2] if candidates else None

def candidate_key(s,o):
    # Locally addressed actions must not collide between different maps.
    if o.kind in ("travel","sleep","wait","building_plan") or o.id.startswith(("talk:","gift:","quest:","ship:","service:")):
        return o.id
    return s["location"]+":"+o.id

def game_minutes(clock):
    return (int(clock)//100)*60+int(clock)%100

def essential_travel(s,o):
    if o.kind!="travel":return False
    dest=o.data.get("goal")
    return (s["location"]=="FarmHouse" and dest=="Farm" and s["time"]<(2200 if s.get("betaVersion") else 1800) and (s["energy"]>=35 or s.get("dailyVersion")==1)
            or s["location"]!="FarmHouse" and dest=="FarmHouse" and (s["time"]>=1530 or s["energy"]<35 or objective(o)=="night"))

def essential_key(s,o):
    return s["location"]+"->"+str(o.data.get("goal"))

class Behavior:
    def __init__(self):
        self.day=None
        self.goal=None
        self.counts=Counter()
        self.progress=Counter()
        self.actions=Counter()
        self.moves=Counter()
        self.destinations=Counter()
        self.failures=Counter()
        self.route_recovery={}
        self.visited=Counter()
        self.areas=Counter()
        self.recent=deque(maxlen=24)
        self.crops={}
        self.last=None
        self.motion_streak=0
        self.low_streak=0
        self.productive_family=None
        self.productive_streak=0
        self.wait_streak=0
        self.day_history=deque(maxlen=7)
        self.projects={}
        self.deferred_goal=None
        self.exit_retry={}
        self.edge_retry={}
        self.parcel_known=False
        self.transport_interruptions=0
        self.trip_failures=0
        self.policy=progress_policy.Policy()
    def reset_day(self,s):
        if self.day is not None:
            self.day_history.append({"day":self.day,"attempts":dict(self.counts),"productive":dict(self.progress)})
        if self.goal and self.goal["family"] not in ("rest","exploration","resources"):
            self.deferred_goal=dict(self.goal)
        self.day=life.date_key(s)
        self.goal=None
        self.last=None
        for c in (self.counts,self.progress,self.actions,self.moves,self.destinations,self.failures,self.visited,self.areas):c.clear()
        self.route_recovery.clear()
        self.policy=progress_policy.Policy()
        self.motion_streak=0
        self.low_streak=0
        self.productive_family=None
        self.productive_streak=0
        self.wait_streak=0
        self.exit_retry.clear()
        self.edge_retry.clear()
        self.transport_interruptions=0
        self.trip_failures=0
    def observe(self,s):
        date=life.date_key(s)
        if date!=self.day:self.reset_day(s)
        loc=s["location"]
        xy=tile_of(s)
        area=(loc,xy[0]//5,xy[1]//5)
        if self.last!=area:
            self.areas[area]+=1
            self.last=area
        self.visited[loc]=max(1,self.visited[loc])
        if loc=="FarmHouse":
            w=s.get("world")
            if isinstance(w,dict) and w.get("location")==loc and isinstance(w.get("parcels"),list):
                self.parcel_known=bool(life.rows(w,"parcels"))
        if loc=="Farm":
            try:plots=plots_from(s)
            except NavigationStop:return
            f=s["farm"]
            cx,cy,r=f["centerX"],f["centerY"],f["radius"]
            # The scan is authoritative inside its rectangle. Outside is
            # remembered observation only, useful for revisiting fields.
            for point in list(self.crops):
                if abs(point[0]-cx)<=r and abs(point[1]-cy)<=r:self.crops.pop(point)
            for point,p in plots.items():
                if p.get("kind")=="crop" and not p.get("dead"):
                    self.crops[point]={"date":date,"dry":eligible(p,"water"),"ripe":eligible(p,"harvest")}
    def crop_targets(self,s):
        date=life.date_key(s)
        return [point for point,p in self.crops.items() if p["date"]!=date or p["dry"] or p["ripe"]]
    def context(self,s):
        return {"policy_version":"productive_play_v2","game_day":self.day,"active_goal":self.goal,"activity_attempts_today":dict(self.counts),
                "verified_productive_progress_today":dict(self.progress),"consecutive_movement":self.motion_streak,
                "low_value_streak":self.low_streak,"recent_results":list(self.recent)[-10:],
                "observed_crop_tiles":len(self.crops),"crop_tiles_to_recheck":len(self.crop_targets(s)),
                "visited_destinations":dict(self.destinations),
                "limits":dict(DAILY_LIMITS),"prior_days":list(self.day_history),"self_selected_projects":list(self.projects.values())[-5:],
                "deferred_goal_hint":self.deferred_goal,"essential_route_retry":dict(self.exit_retry),"travel_edge_retry":list(self.edge_retry.values()),
                    "known_starter_parcel":self.parcel_known,"transport_interruptions":self.transport_interruptions,"trip_failures_without_work":self.trip_failures,
                    "productive_family_streak":{"family":self.productive_family,"count":self.productive_streak}}
    def cooling_edges(self,s):
        now=game_minutes(s["time"])
        return {edge for edge,v in self.edge_retry.items() if now<v["retry_at"]}
    def note_route_failure(self,edge,clock,error):
        edge=tuple(edge)
        if len(edge)!=2:return
        old=self.edge_retry.get(edge,{})
        count=old.get("failures",0)+1
        self.edge_retry[edge]={"source":edge[0],"destination":edge[1],"failures":count,
            "retry_at":game_minutes(clock)+min(90,30*2**min(count-1,2)),"last_error":str(error)}
        self.trip_failures+=1
    def pause_movement(self,s,o,error):
        """A lost snapshot is neither a blocked tile nor a failed NPC goal.
        Partial walking is safe to replan from the actual observed location.
        Never use this refund for native item/tool/transaction operations.
        """
        if o.kind not in MOVEMENT:return
        obj=objective(o)
        f=family(o)
        key=candidate_key(s,o)
        for c,k in ((self.actions,key),(self.moves,obj),(self.counts,f)):
            c[k]=max(0,c[k]-1)
        if o.kind=="travel":
            dest=o.data["goal"]
            self.destinations[dest]=max(0,self.destinations[dest]-1)
        self.motion_streak=max(0,self.motion_streak-1)
        if f in ("resources","exploration"):self.low_streak=max(0,self.low_streak-1)
        self.transport_interruptions+=1
        if self.recent:self.recent[-1].update(result="transport_interrupted",error=str(error),productive=False)
        # Deliberately preserve the goal for fresh-position replanning.
    def select(self,s,opts):
        """Filter objective loops, not player preferences. The model chooses from survivors."""
        if progress_policy.enabled(s):return self.policy.filter(s,opts,self)
        keep=[]
        removed=[]
        bedtime=s["time"]>=(2200 if s.get("betaVersion") else 1800) or s["energy"]<35 and s.get("dailyVersion")!=1
        current=self.goal
        if s.get("farmFirstVersion"):
            import farmfirst,knowledge
            if farmfirst.stage(s,knowledge.ACTIVE)=="early" and current and (current.get("family")=="mining" or
                s["location"] in ("Farm","FarmHouse") and current.get("family") not in farmfirst.FARM_FAMILIES
                and any(o.family in farmfirst.FARM_FAMILIES and o.kind not in ("wait","travel","building_plan") for o in opts)):
                self.goal=None
                current=None
        for o in opts:
            f=family(o)
            obj=objective(o)
            key=candidate_key(s,o)
            why=None
            if essential_travel(s,o):
                # A blocked farmhouse exit/return must not be blacklisted
                # for the entire day. Throttle retries from fresh positions.
                retry=self.exit_retry.get(essential_key(s,o),{})
                if game_minutes(s["time"])<retry.get("retry_at",0) and not (s.get("betaVersion") and objective(o)=="night" and s["time"]>=2300):
                    removed.append({"id":o.id,"reason":"verified essential route retry cooldown","retry":retry})
                    continue
                keep.append(o if f=="rest" else type(o)(**{**asdict(o),"score":max(o.score,95)}))
                continue
            if bedtime or f=="rest" or s.get("goalVersion") and f=="combat":
                keep.append(o)
                continue
            if f in DAILY_LIMITS and self.counts[f]>=DAILY_LIMITS[f]:
                why="daily low-value/plan limit"
            elif self.actions[key]>=(12 if o.kind=="approach" and s.get("repairVersion") else 5 if o.kind=="approach" else 2):why="same action attempt limit today"
            elif self.failures[obj]>=2:why="objective repeatedly failed or had no result"
            elif o.kind in MOVEMENT and self.moves[obj]>=(10 if s.get("repairVersion") and o.kind=="approach" else 5):why="objective movement limit without completion"
            elif o.kind=="travel" and not (s.get("goalVersion") and f=="mining" and o.objective.startswith("mine_descent:")) and self.destinations[o.data["goal"]]>=(4 if release.enabled(s) else 2) and not (f in ("quests",
                "crops") and self.destinations[o.data["goal"]]<4):
                why="destination revisited without enough work"
            elif f in ("resources","exploration") and self.low_streak>=2:
                why="two low-value phases in succession"
            elif o.kind in MOVEMENT and not (s.get("goalVersion") and s["location"].startswith("UndergroundMine") and f=="mining" and o.objective.startswith("mine_descent:")) and self.motion_streak>=(10 if s.get("repairVersion") and o.kind=="approach" and f not in ("exploration",
                "resources") else 6):why="movement-only streak limit"
            if why and s.get("coordinationVersion")==1 and o.kind in MOVEMENT and why in ("same action attempt limit today",
                "objective repeatedly failed or had no result","objective movement limit without completion"):
                row=self.route_recovery.get(obj)
                if row and not row["retried"] and game_minutes(s["time"])>=row["retry_at"] and self.motion_streak<6 and f not in ("resources","exploration"):
                    # One motion-only retry after cooldown. Do not refund item actions.
                    row["retried"]=True
                    self.actions[key]=0
                    self.moves[obj]=0
                    self.failures[obj]=0
                    why=None
            if why:
                removed.append({"id":o.id,"reason":why})
                continue
            # Fallback uses the same score and restrictions as the model.
            penalty=min(24,self.counts[f]*4)+self.failures[obj]*12
            if f in ("resources","exploration"):penalty+=min(20,self.low_streak*12)
            bonus=20 if current and current["objective"]==obj else 0
            if self.deferred_goal and self.deferred_goal["objective"]==obj:bonus+=8
            if f=="social" and not self.progress[f]:bonus+=10
            if f=="income" and not self.progress[f]:bonus+=6
            if f=="exploration" and o.kind=="explore":
                xy=o.data["tile"]
                penalty+=12*self.areas[(s["location"],xy[0]//5,xy[1]//5)]
            # Do not penalize real time-sensitive crop/quest actions.
            if urgent(o):penalty=0
            keep.append(type(o)(**{**asdict(o),"score":o.score+bonus-penalty}))
        # Keep pursuing a self-selected specific task across travel and approach
        # rather than picking unrelated destinations on each new snapshot.
        if current and not bedtime and not release.enabled(s):
            matching=[o for o in keep if objective(o)==current["objective"]]
            if matching:
                allowed=[o for o in keep if objective(o)==current["objective"] or (urgent(o) and family(o)!="rest") or (s.get("goalVersion") and s["location"].startswith("UndergroundMine") and family(o) in ("rest",
                    "combat")) or (s.get("repairVersion") and o.kind=="estate" and o.data.get("action")=="relocate") or (s["time"]>=1630 and o.kind=="travel" and family(o)=="rest")]
                for o in keep:
                    if o not in allowed:removed.append({"id":o.id,"reason":"finish self-selected active objective first"})
                keep=allowed
        # Local progress beats aimless walking after several movements or
        # blocked trips, without choosing a specific task/NPC for the model.
        def concrete(o):
            return family(o) not in ("rest","resources","exploration","blueprint") and o.kind in ("life","farm","layout","approach","estate","plan_bed","fish","eat","redesign","refill_water")
        if not bedtime:
            local=[o for o in keep if concrete(o)]
            direct=[o for o in local if o.kind not in MOVEMENT]
            if local:
                filtered=[]
                for o in keep:
                    if o.kind=="wait" and s["energy"]>=50:
                        removed.append({"id":o.id,"reason":"verified productive opportunity available"})
                    elif family(o)=="exploration" and not essential_travel(s,o):
                        removed.append({"id":o.id,"reason":"local concrete objective available"})
                    elif direct and (self.motion_streak>=2 or self.trip_failures>=2) and o.kind=="travel" and not essential_travel(s,
                        o) and not urgent(o) and not (current and objective(o)==current["objective"]):
                        removed.append({"id":o.id,"reason":"complete an available local activity before another trip"})
                    else:filtered.append(o)
                if filtered:keep=filtered
        # After several verified successes in one category, offer a different
        # concrete activity when possible. Do not interrupt urgent crops,
        # available delivery quests, or a multi-step goal in progress.
        if not bedtime and not (current and any(objective(o)==current["objective"] for o in keep)):
            alternatives=[o for o in keep if family(o) not in (self.productive_family,"rest","exploration","resources","blueprint")]
            if alternatives and self.productive_streak>=3 and not s.get("dailyVersion"):
                filtered=[]
                for o in keep:
                    if family(o)==self.productive_family and not urgent(o):
                        removed.append({"id":o.id,"reason":"vary activity after three verified successes"})
                    else:filtered.append(o)
                keep=filtered
            if self.wait_streak>=2 and any(family(o) not in ("rest","exploration","resources","blueprint") for o in keep):
                keep=[o for o in keep if o.kind!="wait"]
                removed.append({"id":"wait","reason":"repeated waits while a concrete activity is available"})
        # If alternatives exist after a pair of low-value actions, never let
        # different stone IDs or random tiles defeat the loop guard.
        if any(essential_travel(s,o) for o in keep):
            # Waiting is not a solution while a required exit is available.
            # Keep real indoor work / other meaningful alternatives.
            if any(o.kind=="wait" for o in keep):
                removed.append({"id":"wait","reason":"required exit is available; attempt the live route"})
                keep=[o for o in keep if o.kind!="wait"]
        if s.get("navigationVersion",0)>=2 and not bedtime:
            recovery=[o for o in opts if family(o)=="recovery" and self.actions[candidate_key(s,o)]<2 and self.failures[objective(o)]<2]
            concrete_work=[o for o in keep if o.kind!="wait" and family(o) not in ("recovery","exploration","resources","blueprint")]
            if concrete_work:
                # Keep recovery as a last resort if the agenda subsequently
                # defers all of the concrete activities.
                keep=[o for o in keep if family(o)!="recovery"]+recovery
            elif recovery:
                # A productive work-zone return is independent of daily
                # low-value, movement and destination exploration budgets.
                keep=[o for o in keep if o.kind!="wait" and family(o)!="recovery"]+recovery
        if not keep:
            keep=[o for o in opts if o.kind=="wait"]
        return keep,removed
    def begin(self,s,o,answer):
        obj=objective(o)
        f=family(o)
        old=self.goal
        if old and f=="rest" and old["family"] not in ("rest","exploration","resources"):
            self.deferred_goal=dict(old)
        changed=not old or old["objective"]!=obj
        self.goal={"objective":obj,"family":f,"description":answer.get("goal",o.why),
                   "since":s["time"],"steps":0} if changed else dict(old)
        self.goal["steps"]+=1
        self.counts[f]+=1
        self.actions[candidate_key(s,o)]+=1
        if o.kind in MOVEMENT:
            self.motion_streak+=1
            self.moves[obj]+=1
            if o.kind=="travel":self.destinations[o.data["goal"]]+=1
        if f in ("resources","exploration"):self.low_streak+=1
        self.wait_streak=self.wait_streak+1 if o.kind=="wait" else 0
        entry={"day":self.day,"time":s["time"],"location":s["location"],"action":o.id,"family":f,
               "objective":obj,"result":"attempted","progress":False}
        self.recent.append(entry)
        if progress_policy.enabled(s):self.policy.chosen(s,o)
        return {"old_goal":old,"new_goal":dict(self.goal),"changed":changed}
    def finish(self,before,after,o,outcome,meta=None):
        f=family(o)
        obj=objective(o)
        meta=meta or {}
        achieved=verified_progress(before,after,o,outcome,meta)
        productive=achieved and f not in ("resources","exploration","blueprint","rest") and o.kind not in MOVEMENT
        if self.recent:
            self.recent[-1].update(result=outcome,progress=achieved,productive=productive,
                                   arrival=after.get("location"),game_time=after.get("time"))
        if productive:
            self.progress[f]+=1
            self.motion_streak=0
            self.low_streak=0
            self.trip_failures=0
            self.destinations.clear()
            if self.productive_family==f:self.productive_streak+=1
            else:
                self.productive_family=f
                self.productive_streak=1
        elif o.kind=="wait" and before.get("time")!=after.get("time"):
            # A time change offers new NPC/shop opportunities, not a new
            # daily resource budget. Don't permanently freeze on a bad route.
            self.motion_streak=max(0,self.motion_streak-2)
            self.low_streak=max(0,self.low_streak-1)
        if o.kind=="travel" and outcome!="confirmed" and meta.get("failed_edge") and not before.get("navigationVersion",0)>=2:
            self.note_route_failure(meta["failed_edge"],after.get("time",before["time"]),meta.get("error","route blocked"))
        if essential_travel(before,o):
            key=essential_key(before,o)
            if outcome=="confirmed" and after.get("location")==o.data.get("goal"):
                self.exit_retry.pop(key,None)
                self.motion_streak=0
            elif not meta.get("failed_portal"):
                self.note_exit_failure(key,after.get("time",before["time"]),meta.get("error","journey not confirmed"))
        if o.kind in MOVEMENT:
            if outcome!="confirmed" and not meta.get("failed_portal"):
                self.failures[obj]+=1
                self.goal=None
                if before.get("coordinationVersion")==1 and meta.get("error") and not any(x in str(meta["error"]).lower() for x in ("lease","permission","foreground","stale","menu","animation")):
                    row=self.route_recovery.setdefault(obj,{"retried":False})
                    row["retry_at"]=game_minutes(after["time"])+40
            elif f in ("exploration","recovery"):
                self.goal=None
                if f=="recovery":
                    self.motion_streak=0
                    self.low_streak=0
                    self.trip_failures=0
                    # A newly reached area may contain a viable approach to
                    # an earlier objective. Retain confirmed action counts,
                    # but grant one fresh movement attempt per previously
                    # failed movement objective.
                    for k in self.moves:
                        if self.failures[k]:
                            self.moves[k]=min(self.moves[k],3)
                            self.failures[k]=min(self.failures[k],1)
            elif not progress_policy.enabled(before) and self.moves[obj]>=(10 if before.get("repairVersion") and o.kind=="approach" else 5):
                self.goal=None
        elif o.id.startswith("quest_gather:") and achieved:
            # Picking up a required item is a subtask, not quest completion.
            self.moves.pop(obj,None)
        elif f=="rest" or productive or achieved or outcome=="planned":
            if self.deferred_goal and self.deferred_goal["objective"]==obj:self.deferred_goal=None
            self.goal=None
        else:
            self.failures[obj]+=1
            self.goal=None
        if productive:self.moves.pop(obj,None)
        if progress_policy.enabled(before):self.policy.record(before,after,o,outcome,productive,meta)
        if "blueprint" in meta:
            p=meta["blueprint"]
            self.projects[p["project"]["name"]]=p
        if "project_quote" in meta:
            p=meta["project_quote"]
            self.projects[p["kind"]]=p
        return {"family":f,"objective":obj,"verified_progress":achieved,"productive":productive,
                "outcome":outcome,"remaining_goal":self.goal,"attempts_today":dict(self.counts),
                "progress_today":dict(self.progress),"phase_detail":meta}
    def note_exit_failure(self,key,clock,error):
        previous=self.exit_retry.get(key,{})
        count=previous.get("failures",0)+1
        retry=game_minutes(clock)+min(60,10*2**min(3,count-1))
        self.exit_retry[key]={"failures":count,"retry_at":retry,"last_error":str(error)}
    def interrupt(self,o):
        # An uncertain partial attempt is charged and not blindly repeated.
        obj=objective(o)
        if o.kind in MOVEMENT:
            self.transport_interruptions+=1
            if self.recent:self.recent[-1]["result"]="interrupted; replan from fresh position"
            return
        self.failures[obj]+=1
        if self.recent:
            entry=self.recent[-1]
            entry["result"]="interrupted"
            if o.kind=="travel" and ((entry["location"]=="FarmHouse" and o.data.get("goal")=="Farm") or o.data.get("goal")=="FarmHouse"):
                self.note_exit_failure(entry["location"]+"->"+str(o.data["goal"]),entry["time"],"connection interrupted; no replay")
        self.goal=None
    def close_unavailable_goal(self,opts):
        if self.goal and not any(objective(o)==self.goal["objective"] for o in opts):
            old=self.goal
            self.goal=None
            return old
        return None

def verified_progress(before,after,o,outcome,meta):
    if o.kind in MOVEMENT or o.kind in ("wait","building_plan"):return False
    if o.kind in ("farm","layout"):
        return sum(int(meta.get("farm_counts",{}).get(k,0)) for k in ("water","harvest","plant","till"))>0
    if o.kind=="sleep":return outcome=="confirmed" and life.date_key(before)!=life.date_key(after)
    if o.id.startswith("service:"):
        # Opening a menu alone is not progress. A real purchase, repair,
        # upgrade, or inventory change after the menu must be observed.
        w1=before.get("world") or {}
        w2=after.get("world") or {}
        def inv(s):return Counter({i["id"]:life.count_item(s,i["id"]) for i in s.get("inventory",[]) if i.get("id")})
        return (before.get("money")!=after.get("money") or inv(before)!=inv(after)
                or w1.get("repairs")!=w2.get("repairs") or w1.get("houseUpgradeDays")!=w2.get("houseUpgradeDays"))
    return outcome=="confirmed"
