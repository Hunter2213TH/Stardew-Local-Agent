"""Observer subsystem: runtime. """
from __future__ import annotations
import game_data
import argparse
import time
import uuid
from collections import Counter
from dataclasses import asdict
import knowledge
import daily
import atlas
import gameplay_routines
import reflex
import inference
import executive
import mission_runtime as mr
import mission_engine
import task_director
import recovery_controller
import wait_diagnostics
import daily_metrics
import portal_memory
from pathlib import Path
import decision_authority, progress_policy
import crafting_policy
import release
import npc_commitment
import agent
import audit
import autonomy_context as ac
import life
import journey
import worldtravel
import agency
from navigation import Grid
from navigation import NavigationStop
from navigation import ObservationInterrupted
from navigation import observation_interrupted
from navigation import tile_of
from navigation import manhattan
from farming import FarmDriver

from observer_types import Option
from observer_lease import Lease
from observer_options import options
from observer_options import shortlist
from observer_planning import choose_activity
from observer_planning import decision
from observer_planning import request_model
from observer_planning import routine_answer
from observer_menu import MENU_PROGRESS
from observer_menu import menu_cycle
from observer_menu import resumable_state
from observer_actions import execute
import bed_entry
import cognitive
import coordination
import farmfirst
import minebrain
import minecontrol
import predictive_schedule
import progression
import projects
import sectors
import strategy

class Recovery:
    """One research experiment across multiple fresh, non-replayed leases."""
    def __init__(self):
        self.log=None
        self.history=[]
        self.attempts=Counter()
        self.visits=Counter()
        self.seen=set()
        self.day=None
        self.session=None
        self.finished=False
        self.lease=None
        self.behavior=agency.Behavior()
        self.knowledge=None
        from night_transition import SleepTransition
        self.sleep_transition=SleepTransition()
    def bind(self,s):
        if self.log is None:self.log=audit.Audit(s)
        else:self.log.rebind(s)
        date=life.date_key(s)
        if self.day!=date or self.session!=s["session"]:
            self.attempts.clear()
            self.visits.clear()
            self.seen.clear()
        self.day=date
        self.session=s["session"]
        return self.log
    def finish(self,reason):
        if self.log and not self.finished:
            self.finished=True
            self.log.finish(self.log.last,reason)

def select_goal(s,profile,behavior,seen,attempts,visits,history,lease,predictive,strategic,cog):
    try:raw=options(s,seen,attempts,visits,behavior)
    except NavigationStop as e:
        if "stale" not in str(e).lower() and "too old" not in str(e).lower():raise
        time.sleep(.1)
        return None
    if strategic and not progress_policy.enabled(s):sectors.note_no_option(s,profile,raw)
    base=cognitive.allowed_options(s,profile,raw) if progress_policy.enabled(s) and cog else raw
    permitted,removed=behavior.select(s,base)
    abandoned=None if progress_policy.enabled(s) else behavior.close_unavailable_goal(permitted)
    if abandoned:
        audit.emit("goal_abandoned",s,{"goal":abandoned,"reason":"no longer actionable under live state and loop limits"},full=True)
        permitted,removed=behavior.select(s,raw)
    if strategic and progress_policy.enabled(s):sectors.note_no_option(s,profile,permitted)
    opts=shortlist(permitted)
    if not opts:
        opts=[Option("wait","wait","Wait for a new verified opportunity",{},5,"rest","wait")]
    if removed:
        signature=(s["time"],s["location"],tuple((r["id"],r["reason"]) for r in removed),tuple(o.id for o in opts))
        if not progress_policy.enabled(s) or signature!=getattr(behavior.policy,"last_filter",None):
            if progress_policy.enabled(s):behavior.policy.last_filter=signature
            audit.emit("behavior_filter",s,{"excluded":removed,"remaining":[o.id for o in opts]},full=False)
    if s.get("farmFirstVersion") and s["location"].startswith("UndergroundMine"):
        interrupt=minecontrol.choose(s,raw,profile)
    else:interrupt=reflex.pick(s,permitted if progress_policy.enabled(s) else cognitive.allowed_options(s,profile,raw) if cog else permitted or opts)
    if interrupt:
        inference.preempt_background(3)
        audit.emit("reflex_priority",s,{"alert":getattr(reflex.detect(s),"code","mine_controller"),"choice":interrupt.id},full=False,action=interrupt.id,outcome="selected")
        choice,ans=routine_answer(s,interrupt)
    elif strategic and not farmfirst.mine_location(s["location"]):
        if cog:
            candidates=permitted if progress_policy.enabled(s) else cognitive.allowed_options(s,profile,raw)
            director=decision_authority.owner(s)
            forced=progress_policy.enabled(s) and not cognitive.night_locked(s,profile) and behavior.policy.review_due(s,permitted)
            if director.review_due(s,profile,candidates) or forced:
                if forced:
                    behavior.policy.last_review=time.monotonic()
                    behavior.policy.reviews+=1
                try:
                    executive.status(s,lease.run,"THINKING","STRATEGY RECOVERY" if mr.enabled(s) and mr.review_kind(s,profile)=="recovery" else "DAILY PLAN")
                    director.review(s,profile,candidates,request_model,refresh=lambda:lease.state(passive=True))
                except NavigationStop as e:
                    if "stale" not in str(e).lower() and "too old" not in str(e).lower():raise
                    audit.emit("plan_invalidated",s,{"reason":str(e)},action="planning",outcome="reobserve")
                    time.sleep(.15)
                return None
            if predictive_schedule.enabled(s):predictive.update(s,profile,raw,permitted)
            pick=director.pick(s,profile,raw,permitted)
        else:pick=strategy.pick(s,profile,raw,permitted)
        if pick is None:
            time.sleep(.25)
            return None
        if cog and not release.enabled(s):
            prior=pick
            pick=mission_engine.choose(s,profile,raw,permitted,pick)
            if pick is None:
                time.sleep(.25)
                return None
            # Preserve a director's recovery or continued mission; normal choices retain LLM arbitration.
            if pick is prior:pick,tactical_ans=cognitive.tactical_pick(s,profile,pick,raw,permitted,history,decision)
            else:tactical_ans=None
            choice,ans=(pick,tactical_ans) if tactical_ans is not None else routine_answer(s,pick)
        else:
            if progress_policy.enabled(s) and pick.kind=="wait":
                behavior.policy.observe_idle(s,raw,permitted,waiting=True)
                alternative=recovery_controller.alternate(s,profile,behavior.policy,permitted)
                if alternative is not None:
                    choice,ans=routine_answer(s,alternative)
                    return choice,ans,raw,permitted,opts
                key=(s["time"],s["location"],tile_of(s),behavior.policy.stage)
                if behavior.policy.last_wait_key==key:
                    executive.status(s,lease.run,"STANDBY","RECOVERY" if behavior.policy.stage else "WAITING","", "Validating live work")
                    time.sleep(.3)
                    return None
                behavior.policy.last_wait_key=key
            choice,ans=routine_answer(s,pick)
    elif daily.active(s):
        agenda=daily.agenda_state(profile,s)
        if s.get("farmFirstVersion") and farmfirst.stage(s,profile)=="early":
            if agenda is None:agenda=daily.make_agenda(profile,s,"farm_growth","CPU farm foundation: maintain crops, clear and develop owned farm")
            if agenda.get("farmFirst")!=1:
                agenda["farmFirst"]=1
                agenda["order"]=progression.priorities(s,profile)
                if (agenda.get("active_block") or {}).get("family")=="mining":agenda["active_block"]=None
                profile.dirty=True
                audit.emit("farm_first_policy",s,{"stage":"early","mine_entry":False,"order":agenda["order"]},action="agenda",outcome="planned")
        elif daily.needs_revision(s,agenda):
            agenda=daily.plan_today(profile,s,opts,behavior.context(s),history,request_model,agenda)
        pick=daily.choose_routine(s,permitted or opts,agenda,profile)
        # If all concrete work is deferred, observe rather than let
        # the LLM reselect a quarantined route.
        if pick is None:
            pick=next((o for o in opts if o.kind=="wait"),None)
            if pick is None:
                if not agenda.get("last_deferred_log")==s["time"]:
                    audit.emit("routine_block_end",s,{"reason":"No eligible work; reobserve next game tick","time":s["time"]},full=False,outcome="deferred")
                    agenda["last_deferred_log"]=s["time"]
                executive.status(s,lease.run,"STANDBY","")
                time.sleep(.5)
                return None
        tactical=gameplay_routines.tactical_choices(s,pick,[o for o in opts if o.kind!="travel" or pick.kind=="travel"],agenda) if s.get("betaVersion") else []
        # Let the LLM choose the specific NPC/gift when it reaches a social phase.
        if tactical:
            choice,ans=decision(s,tactical,history,"tactical_plan",planning=behavior.context(s))
            agenda.setdefault("specialist_consulted",{})[pick.family]=s["time"]
            profile.dirty=True
        elif pick and pick.family=="social":
            social=[o for o in opts if o.family=="social" and (o.kind!="travel" or pick.kind=="travel")]
            if len(social)>1 and not profile.data["romance"].get("target") and not (s.get("betaVersion") and agenda.get("relationship_consulted")):
                choice,ans=decision(s,social,history,"relationship",planning=behavior.context(s))
                if s.get("betaVersion"):
                    agenda["relationship_consulted"]=True
                    profile.dirty=True
                target=choice.data.get("npc")
                if target and any(n.get("id")==target and n.get("datable") is True for n in life.rows(life.world(s),"npcs")):
                    profile.data["romance"]["target"]=target
                    profile.dirty=True
            else:choice,ans=routine_answer(s,pick)
        else:choice,ans=routine_answer(s,pick) if pick else choose_activity(s,opts,history,planning=behavior.context(s))
    else:choice,ans=choose_activity(s,opts,history,planning=behavior.context(s))
    if release.enabled(s) and strategic:
        # Intent is committed before refreshing moving coordinates.
        # A new location can invalidate the move without replacing NPC.
        strategy.commit_npc(s,profile,choice)
        locked=strategy.mission(profile)
        if choice.kind=="wait" and npc_commitment.active(locked):
            notice=(life.date_key(s),s["time"],s["location"],locked["id"])
            if getattr(behavior.policy,"npc_hold_notice",None)!=notice:
                behavior.policy.npc_hold_notice=notice
                wait_diagnostics.log(s,choice,raw,permitted,profile)
            executive.status(s,lease.run,"STANDBY","NPC LOCK",locked["destination"],"Wait for "+npc_commitment.name(locked))
            time.sleep(.7)
            return None
    return choice,ans,raw,permitted,opts

def refresh_goal(s,choice,ans,day,lease,seen,attempts,visits,behavior,profile,cog,strategic,repeated):
    # Discard stale actions after the model call, re-evaluate actual state.
    live=lease.state(passive=True)
    if not live.get("ready") or life.date_key(live)!=day or live["location"]!=s["location"] or tile_of(live)!=tile_of(s):
        audit.emit("decision_invalidated",live,{"choice":choice.id,"reason":"Game state changed during inference"},outcome="stale")
        return None
    try:
        Grid.parse(live)
        life.world(live)
    except NavigationStop:
        audit.emit("decision_invalidated",live,{"choice":choice.id,"reason":"Waiting for fresh map/world after planning"},outcome="stale")
        time.sleep(.15)
        return None
    try:refreshed=options(live,seen,attempts,visits,behavior)
    except NavigationStop as e:
        if "stale" not in str(e).lower() and "too old" not in str(e).lower():raise
        time.sleep(.1)
        return None
    base=cognitive.allowed_options(live,profile,refreshed) if progress_policy.enabled(live) and cog else refreshed
    updated,_=behavior.select(live,base)
    if live.get("farmFirstVersion") and live["location"].startswith("UndergroundMine"):
        updated=refreshed
        critical=minecontrol.choose(live,updated,profile)
    elif live.get("strategyVersion"):
        allowed=[o for o in refreshed if strategy.can_depart(live,profile,o) and (not cog or cognitive.allow(live,profile,o))]
        critical=reflex.pick(live,updated if progress_policy.enabled(live) else allowed)
        if progress_policy.enabled(live):
            ids={o.id for o in allowed}
            updated=[o for o in updated if o.id in ids]
        else:updated=allowed
    else:critical=reflex.pick(live,updated)
    if critical and critical.id!=choice.id:
        audit.emit("reflex_priority",live,{"choice":critical.id,"replaced":choice.id},full=False,outcome="replan")
        return None
    if critical and critical.id==choice.id:updated=[critical]+updated
    new=next((o for o in updated if o.id==choice.id),None)
    locked=strategy.mission(profile) if release.enabled(live) and strategic else None
    if npc_commitment.active(locked) and npc_commitment.is_option(choice) and strategy.matches(locked,choice):
        # A different fresh phase for the SAME NPC is a continuation,
        # not a changed goal. Avoid poisoning attempts on stale tiles.
        fresh_same=[o for o in updated if strategy.matches(locked,o) and npc_commitment.is_option(o)
                    and (o.kind!="travel" or o.data.get("goal")==locked["destination"] and npc_commitment.route_ready(live,locked))]
        if new not in fresh_same:
            new=max(fresh_same,key=lambda o:(o.kind not in agency.MOVEMENT,o.score)) if fresh_same else None
        if not new:
            audit.emit("npc_lock_reobserve",live,{"npc":npc_commitment.name(locked),"reason":"Fresh phase unavailable; keep identity"},action=choice.id,outcome="stale")
            time.sleep(.15)
            return None
        if choice.kind!=new.kind or choice.id!=new.id:
            choice,ans=routine_answer(live,new)
    if choice.kind=="wait" and not new and not updated:
        new=choice
    if not new and not progress_policy.enabled(live) and live.get("betaVersion") and choice.kind=="life" and choice.data.get("name")=="talk":
        npc=gameplay_routines.current_npc(live,choice.data.get("npc"))
        item=life.item_at(live,choice.data["slot"])
        if npc and item and item.get("tool") and item.get("id")==choice.data["item_id"] and life.relation(live,
            npc["id"]).get("talked") is not True and manhattan(tile_of(live),(npc["x"],npc["y"]))<=12:
            new=Option(choice.id,choice.kind,choice.why,{**choice.data,"tile":(npc["x"],npc["y"])},choice.score,choice.family,choice.objective)
    # A moving NPC or newly sampled map may update coordinates while
    # preserving the exact self-selected NPC, item and objective.
    same_target=new and choice.kind==new.kind and choice.objective==new.objective and (
        choice.kind=="approach" or (choice.kind=="travel" and live.get("navigationVersion") and choice.data.get("goal")==new.data.get("goal")) or (choice.kind=="life" and choice.data.get("name") in ("talk",
            "gift","deliver","romance") and
            {k:v for k,v in choice.data.items() if k!="tile"}=={k:v for k,v in new.data.items() if k!="tile"}))
    if not new or (choice.data!=new.data and not same_target):
        if npc_commitment.active(locked) and npc_commitment.is_option(choice) and strategy.matches(locked,choice):
            audit.emit("npc_lock_reobserve",live,{"npc":npc_commitment.name(locked),"reason":"Motion changed target geometry; keep identity"},action=choice.id,outcome="stale")
            time.sleep(.15)
            return None
        audit.emit("decision_invalidated",live,{"choice":choice.id,"reason":"Option no longer matches live game state"},outcome="stale")
        repeated[choice.id]+=1
        if repeated[choice.id]>=3:attempts[agency.candidate_key(s,choice)]=12 if choice.kind=="approach" and s.get("repairVersion") else 5 if choice.kind=="approach" else 2
        return None
    choice=new
    return live,choice,ans

def experiment(days=0,initial_state=None,driver=None,start_guard=None,recovery=None):
    s=initial_state if initial_state is not None else life.get_state(ready=False)
    if s.get("observerVersion")!=1 or s.get("journeyVersion")!=2 or s.get("transportVersion")!=3 or s.get("menuVersion")!=2 or s.get("estateVersion")!=1 or s.get("dailyVersion")!=1 or s.get("hotfixVersion")!=1:raise NavigationStop("Install Bridge 1.2 Beta Hot Fix first")
    driver=driver or FarmDriver()
    if start_guard:start_guard(s)
    print("OBSERVER MODE: autonomous in-game purchases, quests, gifts, movement, sleep and design. F9 emergency stop; keep game foreground.",flush=True)
    print("One-click: save is ready, AI will start." if initial_state is not None else "Switch to the loaded single-player game within 60 seconds; no F8 or approvals needed.",flush=True)
    end=time.monotonic()+60
    while not driver.foreground() and time.monotonic()<end:
        if start_guard:start_guard()
        time.sleep(.15)
    if not driver.foreground():raise NavigationStop("Game never became foreground")
    s=agent.read_state()
    if not resumable_state(s) or s.get("observerVersion")!=1 or s.get("journeyVersion")!=2 or s.get("transportVersion")!=3 or s.get("menuVersion")!=2 or s.get("estateVersion")!=1 or s.get("dailyVersion")!=1 or s.get("hotfixVersion")!=1:raise NavigationStop("Need loaded save or supported open menu with Bridge 1.2 Beta Hot Fix")
    if s.get("autonomyRun"):raise NavigationStop("Another observer run is active. F9 stops it.")
    if initial_state is not None and (s.get("session")!=initial_state.get("session") or s.get("saveKey")!=initial_state.get("saveKey")):
        raise NavigationStop("Selected save changed before observer start")
    if start_guard:start_guard(s)
    if recovery is not None:
        if recovery.lease and recovery.lease.thread and recovery.lease.thread.is_alive():
            raise NavigationStop("Previous heartbeat is still closing; waiting before reconnect")
        log=recovery.bind(s)
    else:log=audit.Audit(s)
    lease=Lease(s,log,driver,guard=start_guard,run_id=uuid.uuid4().hex if recovery else None)
    if recovery:
        recovery.lease=lease
        lease.sleep_transition=recovery.sleep_transition
    audit.ACTIVE=log
    ac.ACTIVE=lease
    print("Daily research logs:",log.root,flush=True)
    history=[]
    attempts=Counter()
    visits=Counter()
    seen=set()
    day=life.date_key(s)
    completed_days=0
    if recovery:
        history,attempts,visits,seen=recovery.history,recovery.attempts,recovery.visits,recovery.seen
    behavior=recovery.behavior if recovery else agency.Behavior()
    profile=recovery.knowledge if recovery and recovery.knowledge and recovery.knowledge.check(s) else knowledge.Knowledge(s)
    if not recovery or recovery.knowledge is not profile:
        profile.restore_behavior(behavior)
    if recovery:recovery.knowledge=profile
    profile.rebase(s)
    game_data.sync_installed()
    knowledge.ACTIVE=profile
    if progress_policy.enabled(s) and isinstance(log.root,(str,Path)):
        portal_memory.recover_legacy_log(s,profile,Path(log.root)/(audit.stamp(s)+"_daily.txt"))
    audit.emit("knowledge_loaded",s,{"path":str(profile.path),"beds":len(profile.data["beds"]),"known_maps":len(profile.data["routes"]),"cached_decisions":len(profile.data["decisions"])},full=True)
    previous_day_state=s
    failures=0
    last_location=None
    repeated=Counter()
    reason="Session stopped"
    busy_since=None
    pending_phase=None
    predictive=predictive_schedule.Planner()
    try:
        lease.start()
        while not lease.stop.is_set():
            s=lease.state(passive=True)
            if progress_policy.enabled(s):
                transition=lease.sleep_transition
                was_pending=transition.pending
                transition.sync(s)
                if was_pending and not transition.pending and transition.origin and life.date_key(s)==day and life.date_key(transition.origin)!=day:
                    # A reconnect may already have rebound the research day.
                    # Still summarize the actual preceding day exactly once.
                    log.verified_day(transition.origin,s)
                if lease.sleep_transition.pending and not s.get("menu"):
                    # Keep decisions suspended until a confirmed new day.
                    transition=lease.sleep_transition
                    if (transition.identity==transition.identity_of(s) and s.get("ready")
                            and time.monotonic()-transition.started>=45 and transition.attempts<2):
                        transition.reject()
                        audit.emit("night_transition_pending",s,{"reason":"Same day remains ready after 45s; allow one fresh bed attempt"},action="sleep",outcome="deferred")
                    else:
                        time.sleep(.3)
                        continue
            if s.get("ready"):
                try:
                    Grid.parse(s)
                    life.world(s)
                except NavigationStop:
                    # A new map may briefly be ready before its collision
                    # or world snapshot is published. Do not kill the lease
                    # or choose commands until a fresh observation arrives.
                    busy_since=busy_since or time.monotonic()
                    if time.monotonic()-busy_since>8:raise
                    time.sleep(.12)
                    continue
            if life.date_key(s)!=day and s.get("projectVersion") and ((s.get("lastSaved") or {}).get("date")!=life.date_key(s) or not s.get("ready")):
                pending_key=(s["session"],life.date_key(s),"pending_save")
                if pending_key not in MENU_PROGRESS:
                    MENU_PROGRESS[pending_key]={"attempts":0,"reported":True}
                    audit.emit("night_save_pending",s,{"previous_day":day,"lastSaved":s.get("lastSaved")},action="sleep",outcome="awaiting_verified_save")
                if s.get("menu"):menu_cycle(lease,s,history)
                else:time.sleep(.3)
                continue
            if life.date_key(s)!=day:
                if s.get("nativeTaskVersion")==1:
                    audit.emit("save_supervisor_verified",s,{"previous_day":day,"lastSaved":s.get("lastSaved")},action="sleep",outcome="confirmed")
                audit.emit("behavior_day_review",previous_day_state,behavior.context(previous_day_state),full=True)
                log.verified_day(previous_day_state,s)
                completed_days+=1
                if days and completed_days>=days:
                    reason="Requested game day count completed"
                    break
                day=life.date_key(s)
                attempts.clear()
                visits.clear()
                seen.clear()
                repeated.clear()
                failures=0
                last_location=None
                if recovery:recovery.day=day
            if not s.get("ready"):
                if progress_policy.enabled(s):behavior.policy.pause()
                if mr.enabled(s) and (s.get("menu") or s.get("gameEvent")):
                    mr.pause(s,profile,"native menu/event")
                    mission_engine.pause(s,profile,"native menu/event")
                if s.get("strategyVersion"):
                    if s.get("menu") or s.get("gameEvent"):strategy.pause(s,profile,"game event/menu")
                if s.get("reflexVersion"):executive.status(s,lease.run,"ACTIVE" if s.get("menu") or s.get("gameEvent") or (s.get("fishing") or {}).get("active") else "STANDBY",
                    "MENU" if s.get("menu") else "EVENT" if s.get("gameEvent") else "FISHING" if (s.get("fishing") or {}).get("active") else "")
                if daily.active(s) and (s.get("fishing") or {}).get("active"):daily.fish_continue(lease,s)
                elif s.get("menu"):menu_cycle(lease,s,history)
                else:
                    busy_since=busy_since or time.monotonic()
                    if time.monotonic()-busy_since>120 and not (s.get("reflexVersion") and s.get("gameEvent")):raise NavigationStop("Game remained non-interactive for 120 seconds")
                    time.sleep(.3)
                continue
            busy_since=None
            if s.get("coordinationVersion")==1 and bed_entry.hold(s):
                # Retain the observer lease. Do not dispatch an exhausted bed
                # entry again on every planner loop. Menu/F9 checks precede this.
                executive.status(s,lease.run,"STANDBY","BED RECOVERY","Bed","Wait for next verified entry window")
                time.sleep(.25)
                continue
            if not journey.allowed_location(s["location"]):
                if release.enabled(s) and gameplay_routines.temporary_scene(s):
                    # Do not churn leases or send unsupported scripted-scene input.
                    # Menus above continue through their native guarded handlers.
                    executive.status(s,lease.run,"STANDBY","EVENT","Festival / temporary scene","Await verified native exit")
                    token=(s["session"],life.date_key(s),"temporary_scene")
                    if token not in MENU_PROGRESS:
                        MENU_PROGRESS[token]={"attempts":0,"reported":True}
                        audit.emit("festival_deferred",s,{"reason":"Unsupported temporary scene; holding lease, no blind input"},outcome="observed")
                    time.sleep(.5)
                    continue
                raise NavigationStop("Unsupported location; no commands sent")
            if last_location!=s["location"]:
                visits[s["location"]]+=1
                last_location=s["location"]
            seen.add((s["location"],tile_of(s)))
            behavior.observe(s)
            previous_day_state=s
            if s.get("betaVersion"):
                atlas.record(s,profile)
                gameplay_routines.learn_objects(s,profile)
                gameplay_routines.anticipate(s,profile)
            if s.get("goalVersion"):
                progression.observe(s,profile)
                minebrain.record(s,profile)
                if s.get("farmFirstVersion"):
                    farmfirst.observe(s,profile)
            strategic=strategy.enabled(s)
            cog=strategic and cognitive.enabled(s)
            if strategic:
                sectors.observe(s,profile)
                strategy.observe(s,profile)
                if cog:
                    cognitive.observe(s,profile)
                    projects.observe(s,profile)
                if not farmfirst.mine_location(s["location"]):
                    if not cog and strategy.root(profile).get("plan",{}).get("date")!=life.date_key(s):
                        try:strategy.plan_day(s,profile,request_model)
                        except ObservationInterrupted:time.sleep(.15)
                        # Model calls can outlive the snapshot. Reobserve before
                        # generating any live inputs, even on CPU fallback.
                        continue
                    try:strategy.refresh_dependencies(s,profile)
                    except NavigationStop as e:
                        if "stale" not in str(e).lower() and "too old" not in str(e).lower():raise
                        time.sleep(.1)
                        continue
            selected=select_goal(s,profile,behavior,seen,attempts,visits,history,lease,predictive,strategic,cog)
            if selected is None:continue
            choice,ans,raw,permitted,opts=selected
            refreshed_goal=refresh_goal(s,choice,ans,day,lease,seen,attempts,visits,behavior,profile,cog,strategic,repeated)
            if refreshed_goal is None:continue
            live,choice,ans=refreshed_goal
            if live.get("modularVersion"):
                ex=executive
                ex.status(live,lease.run,"STANDBY" if choice.kind=="wait" else "ACTIVE",ex.skill_name(choice) if choice.kind!="wait" else "",*ex.describe_option(choice,live))
            if cog:
                decision_authority.commit(live,profile,choice)
                mr.begin(live,profile,choice)
                mission_engine.begin(live,profile,choice)
                cognitive.begin(live,profile,choice)
                projects.begin(live,profile,choice)
                projects.local_begin(live,profile,choice)
            if strategic:strategy.begin(live,profile,choice)
            key=agency.candidate_key(live,choice)
            attempts[key]+=1
            goal_change=behavior.begin(live,choice,ans)
            audit.emit("goal_selected",live,{**goal_change,"authority":decision_authority.current_goal(live,profile)} if release.enabled(live) else goal_change,full=True,action=choice.id)
            phase_id=log.choice
            before_seq=audit.emit("phase_before",live,asdict(choice),full=True,action=choice.id)
            pending_phase=(phase_id,before_seq,choice,live)
            phase_meta={}
            if live.get("decisionVersion")==1 and choice.kind=="wait":
                phase_meta["wait_diagnostic"]=wait_diagnostics.log(live,choice,raw,permitted,profile)
            lease.reflex_phase=choice
            try:
                outcome=execute(lease,live,choice,history,phase_meta)
            except reflex.Preempted as e:
                # Never start a competing input owner; movement finally blocks
                # already released keys before this phase is interrupted.
                if choice.kind in agency.MOVEMENT:
                    behavior.pause_movement(live,choice,"reflex priority")
                    attempts[key]=max(0,attempts[key]-1)
                else:behavior.interrupt(choice)
                if strategic:strategy.pause(live,profile,str(e))
                mr.pause(live,profile,str(e))
                mission_engine.pause(live,profile,str(e))
                if live.get("navigationVersion") and choice.kind in agency.MOVEMENT and behavior.goal:
                    behavior.deferred_goal=dict(behavior.goal)
                behavior.goal=None
                audit.emit("phase_after",lease.last,{"before_seq":before_seq,"reason":str(e)},full=True,action=choice.id,outcome="reflex_preempted",decision=phase_id)
                pending_phase=None
                executive.status(lease.last,lease.run,"ACTIVE","REFLEX")
                continue
            except (NavigationStop,ValueError,KeyError,TypeError,RuntimeError,OSError) as e:
                if observation_interrupted(e) or isinstance(e,PermissionError):
                    if choice.kind in agency.MOVEMENT:
                        behavior.pause_movement(live,choice,e)
                        attempts[key]=max(0,attempts[key]-1)
                    else:
                        # Uncertain tool/transaction stays charged. Never blindly replay.
                        behavior.interrupt(choice)
                        if progress_policy.enabled(live):
                            behavior.policy.record(live,live,choice,"unconfirmed",False)
                    if strategic:strategy.pause(live,profile,str(e))
                    mr.pause(live,profile,str(e))
                    mission_engine.pause(live,profile,str(e))
                    audit.emit("phase_after",lease.last,{"before_seq":before_seq,"error":str(e),"goal_retained":behavior.goal},
                        full=True,action=choice.id,outcome="transport_interrupted",decision=phase_id)
                    pending_phase=None
                    if any(x in str(e).lower() for x in ("foreground","state stale","map stale","observation is stale",
                        "map too old","world data stale","no fresh post-","game state changed before autonomous phase","overshot verified corridor",
                        "game not ready","menu/animation","activity scene changed","live state stale")) and not lease.stop.is_set():
                        audit.emit("focus_paused",lease.last,{"reason":str(e)},full=False)
                        print("Transient observation interruption; input released. Waiting for fresh game state...",flush=True)
                        # At this boundary every controller has released held
                        # keys; no new request is submitted during the pause.
                        try:
                            fresh=lease.state(passive=True)
                            audit.emit("focus_resumed",fresh,{"same_lease":True},full=False)
                            continue
                        except ObservationInterrupted:pass
                    raise ObservationInterrupted(str(e)) from e
                outcome="blocked"
                phase_meta["error"]=str(e)
                if isinstance(e,worldtravel.RouteBlocked):phase_meta["failed_edge"]=list(e.edge)
                if isinstance(e,worldtravel.PortalDeferred):phase_meta["failed_portal"]=list(e.portal)
                print(f"ACTION BLOCKED {choice.id}: {e}",flush=True)
                audit.emit("phase_error",lease.last,{"error":str(e)},full=True,action=choice.id,outcome=outcome)
            finally:lease.reflex_phase=None
            if progress_policy.enabled(live) and choice.kind=="sleep" and outcome=="pending_save":
                audit.emit("phase_after",lease.last,{"choice":asdict(choice),"before_seq":before_seq,"outcome":"pending_save"},
                           action="sleep",outcome="pending_save",decision=phase_id)
                pending_phase=None
                continue
            after=lease.state(passive=True)
            if after.get("menu"):
                menu_cycle(lease,after,history,phase_meta)
                after=lease.state()
            if choice.kind=="sleep" and outcome=="pending_save":
                confirmed=life.date_key(after)!=life.date_key(live) and (after.get("lastSaved") or {}).get("date")==life.date_key(after) and after.get("ready")
                if confirmed:outcome="confirmed"
                else:
                    audit.emit("phase_after",after,{"choice":asdict(choice),"before_seq":before_seq,"outcome":"pending_save"},action="sleep",outcome="pending_save",decision=phase_id)
                    pending_phase=None
                    continue
            # Interactions are only productive if the actual game outcome
            # is observed, not merely a dialogue opening or a walk.
            if choice.kind=="life" and choice.data.get("name") in ("talk","gift","deliver","romance"):
                a=life.Action(**{**choice.data,"tile":tuple(choice.data["tile"])})
                if life.verified(live,after,a):outcome="confirmed"
                elif release.enabled(live) and a.name=="talk" and outcome=="dialogue_pending" and phase_meta.get("conversation_speaker")==a.npc:
                    phase_meta["conversation_observed"]=True
                    outcome="confirmed"
                    audit.emit("conversation_verified",after,{"npc":a.npc,"evidence":"native talk opened dialogue from exact NPC; friendship delta not asserted"},action=choice.id,outcome="observed")
                elif outcome=="dialogue_pending":outcome="unconfirmed"
            if choice.kind=="mine_native" and choice.data.get("verb")=="exit" and after["location"]!=live["location"]:
                outcome="confirmed"
            if choice.kind=="eat":
                a=life.Action(**{**choice.data,"tile":tuple(choice.data["tile"])})
                # Wait for native eating animation and energy update.
                until=time.monotonic()+8
                while time.monotonic()<until and not life.verified(live,after,a) and not after.get("menu"):
                    time.sleep(.15)
                    after=lease.state()
                outcome="confirmed" if life.verified(live,after,a) else "unconfirmed"
            if daily.active(live) and choice.kind=="life" and choice.data.get("name") in ("mail","quest_board"):
                if mr.enabled(live) and phase_meta.get("quest_board_inspected"):
                    mr.state(live,profile)["board_checked"]=True
                    profile.dirty=True
                q0=life.rows(life.world(live,fresh=False),"quests")
                q1=life.rows(life.world(after,fresh=False),"quests")
                outcome="confirmed" if q0!=q1 or live.get("inventory")!=after.get("inventory") or mr.enabled(live) and (phase_meta.get("mail_read") or phase_meta.get("quest_board_inspected")) else "observed"
            if live.get("farmFirstVersion") and choice.kind in ("mine_native","mine_move") and outcome=="target_changed":
                attempts[key]=max(0,attempts[key]-1)
                behavior.goal=None
                audit.emit("phase_after",after,{"choice":asdict(choice),"outcome":"target_changed","before_seq":before_seq},action=choice.id,outcome="reobserve",decision=phase_id)
                pending_phase=None
                continue
            report=behavior.finish(live,after,choice,outcome,phase_meta)
            if strategic:
                sectors.record(live,profile,choice,outcome)
                strategy.record(live,after,profile,choice,outcome,phase_meta)
                if cog:
                    cognitive.record(live,after,profile,choice,outcome,report,phase_meta)
                    projects.record(live,after,profile,choice,outcome)
                    projects.local_record(live,after,profile,choice,outcome)
                    mr.record(live,after,profile,choice,outcome,phase_meta)
                    mission_engine.record(live,after,profile,choice,outcome,phase_meta,report)
                    task_director.record(live,after,profile,choice,outcome,phase_meta)
                    if live.get("coordinationVersion")==1:
                        coordination.record(live,profile,choice,outcome,phase_meta)
                    crafting_policy.record(live,after,profile,choice,outcome)
            if live.get("goalVersion"):
                progression.record(live,profile,choice,report)
                if live.get("farmFirstVersion"):
                    farmfirst.record(live,profile,choice,outcome,report)
            if live.get("repairVersion") and choice.kind=="approach" and outcome=="confirmed" and tile_of(live)!=tile_of(after):
                # Bounded by persistent per-target waypoint visit history and
                # daily block movement cap, not by arbitrary attempt count.
                attempts[key]=max(0,attempts[key]-1)
            if daily.active(live):
                daily.update_agenda(profile,live,choice,outcome,report)
                if choice.kind=="life" and choice.data.get("name")=="service" and (outcome in ("blocked","unconfirmed",
                    "observed") or choice.objective=="seed_shop" and not phase_meta.get("shop_opened")):
                    daily.cool_service(live,profile,choice.objective)
            profile.learn(live,opts,choice,report["productive"],outcome)
            profile.capture_behavior(behavior,after)
            profile.flush(after)
            if choice.kind=="life" and choice.data.get("name")=="ship" and outcome=="confirmed":
                shipped=life.world(after,fresh=False).get("shipping",{})
                audit.emit("shipping_pending",after,{"item":choice.data["item_id"],"count":choice.data.get("stack"),
                    "pending_bin":shipped,"payment":"after native overnight shipping and save"},full=False,action=choice.id,outcome="confirmed")
                print("SHIPPING CONFIRMED: produce placed in shipping bin; sale paid after overnight save.",flush=True)
            if report["productive"]:
                print(f"WORK CONFIRMED [{audit.game_clock(after)}] {choice.id} | today: {dict(behavior.progress)}",flush=True)
            if life.date_key(after)==day:
                behavior.observe(after)
                previous_day_state=after
            else:previous_day_state=live
            audit.emit("goal_progress",after,report,full=True,action=choice.id,outcome="progress" if report["productive"] else "no_productive_progress")
            audit.emit("phase_after",after,{"choice":asdict(choice),"outcome":outcome,"before_seq":before_seq,"behavior":report,
                "gold_delta":after["money"]-live["money"] if life.date_key(after)==life.date_key(live) else None,
                "energy_delta":after["energy"]-live["energy"],
                "quest_completed_ids":daily_metrics.verified_quest_ids(live,after,choice,outcome) if life.date_key(after)==life.date_key(live) else [],
                "game_minutes_elapsed":max(0,knowledge.minutes(after["time"])-knowledge.minutes(live["time"])) if life.date_key(after)==life.date_key(live) else None},
                full=True,action=choice.id,outcome=outcome,decision=phase_id)
            pending_phase=None
            history.append({"day":audit.stamp(after),"time":after["time"],"action":choice.id,"goal":ans["goal"],
                "result":outcome,"family":choice.family,"objective":choice.objective,"productive":report["productive"],"error":phase_meta.get("error"),
                "gold_delta":after["money"]-live["money"],"energy_delta":after["energy"]-live["energy"]})
            if len(history)>100:del history[:-100]
            if outcome in ("blocked","unconfirmed","stopped","return incomplete","no_site","no_work"):
                # An unconfirmed tool/transaction is never blindly replayed.
                # A purely blocked route may be re-planned once from live state.
                if outcome!="blocked" or choice.kind not in ("travel","approach","explore"):
                    attempts[key]=12 if choice.kind=="approach" and live.get("repairVersion") else 5 if choice.kind=="approach" else 2
                failures+=1
            else:failures=0
            # No blind replay of uncertain native action; continue by choosing
            # a different verified option. Persistent navigation failure stops.
            if failures>=6:
                if not live.get("betaVersion"):raise NavigationStop("Six consecutive blocked/unconfirmed actions")
                audit.emit("navigation_recovery",after,{"reason":"Repeated failures; reset movement goal and inspect current geometry, preserving transaction limits"},full=True,outcome="replan")
                behavior.goal=None
                behavior.motion_streak=0
                failures=0
                time.sleep(.4)
            if choice.kind=="wait":
                # Waiting is repeatable because it emits no game input.
                attempts[key]=0
            if choice.kind=="sleep" and outcome not in ("confirmed","pending_save"):
                # Alternate verified bed approaches are safe; do not restart
                # the whole observer for a failed movement. An open sleep
                # question is handled separately by menu_cycle.
                if live.get("coordinationVersion")==1:
                    bed_entry.failed(after,phase_meta.get("error",outcome))
                audit.emit("sleep_recovery",after,{"reason":"Bounded fresh bed recovery; retain observer lease" if live.get("coordinationVersion")==1 else "Retry only a different live bed approach, retain observer lease"},
                    full=True,outcome="replan")
                attempts[key]=0
                time.sleep(.5)
            time.sleep(.12)
        reason=lease.reason or reason
    except KeyboardInterrupt:reason="User stopped process"
    except Exception as e:
        reason=f"{type(e).__name__}: {e}"
        # Preserve the exact foreground / heartbeat failure, not a generic OR.
        if lease.reason:reason=lease.reason
        else:lease.end(reason,"observer_main",exception=type(e).__name__)
    finally:
        predictive.close()
        diagnostics=dict(lease.failure)
        lease.close()
        try:
            profile.capture_behavior(behavior,lease.last)
            profile.flush(lease.last)
        except (OSError,ValueError) as e:print("Knowledge finalization failed:",e,flush=True)
        knowledge.ACTIVE=None
        try:
            if pending_phase:
                phase_id,before_seq,interrupted,initial=pending_phase
                if interrupted.kind in agency.MOVEMENT:
                    behavior.pause_movement(initial,interrupted,reason)
                    key=agency.candidate_key(initial,interrupted)
                    attempts[key]=max(0,attempts[key]-1)
                else:behavior.interrupt(interrupted)
                log.emit("phase_after",lease.last,{"before_seq":before_seq,"reason":reason},full=True,action=interrupted.id,outcome="interrupted",decision=phase_id)
            log.emit("behavior_snapshot",lease.last,behavior.context(lease.last),full=True)
            if recovery:
                log.emit("connection_lost",lease.last,{"reason":reason,"lease":lease.run,"diagnostics":diagnostics},full=True,outcome="paused")
                log.choice=None
            else:log.finish(lease.last,reason)
        except (OSError,ValueError) as e:print("Log finalization failed:",e)
        audit.ACTIVE=None
        ac.ACTIVE=None
        print("OBSERVER PAUSED:" if recovery else "OBSERVER STOPPED:",reason,"\nLogs:",log.root,flush=True)
    return reason

def main():
    p=argparse.ArgumentParser()
    p.add_argument("--days",type=int,default=0,help="0=run until F9; otherwise stop after N verified game days")
    args=p.parse_args()
    if args.days<0:raise SystemExit("days must be >=0")
    try:experiment(args.days)
    except (NavigationStop,OSError,ValueError,TypeError,KeyError,RuntimeError) as e:
        print("Observer could not start:",e)
        return 1
    return 0

