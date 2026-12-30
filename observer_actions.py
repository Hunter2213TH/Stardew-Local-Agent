"""Observer subsystem: actions. """
from __future__ import annotations
import time
import homestead
import knowledge
import daily
import atlas
import gameplay_routines
import agent
import audit
import design
import life
import longrun as lr
import journey
import worldtravel
import agency
from navigation import Grid
from navigation import NavigationStop
from navigation import observation_interrupted
from navigation import tile_of
from navigation import wait_for_arm
from farming import plots_from
from memory import Memory

from observer_types import Option
from observer_planning import decision
from observer_estate import estate_execute
from observer_menu import menu_cycle
from observer_menu import menu_progress
from observer_menu import native_menu
import loot
import minecontrol

def execute(lease,s,opt,history,phase_meta=None):
    kind=opt.kind
    d=opt.data
    if phase_meta is None:phase_meta={}
    if kind=="refill_water":
        try:return gameplay_routines.refill(lease,s,tuple(d["tile"]))
        except NavigationStop as exc:
            if not observation_interrupted(exc):gameplay_routines.note_water_failure(s,knowledge.ACTIVE,tuple(d["tile"]))
            raise
    if kind in ("eat","fish"):
        a=life.Action(**{**d,"tile":tuple(d["tile"])})
        result=life.perform(s,a,True)
        if kind=="fish" and result=="fish_pending":return daily.fish_continue(lease,s)
        return result
    if kind=="loot":return loot.collect(lease,s,d)
    if kind=="estate":return estate_execute(lease,s,d)
    if kind=="redesign":
        profile=knowledge.ACTIVE
        if not profile or daily.redesign_candidate(s,Grid.parse(s),plots_from(s),profile)!=d:raise NavigationStop("Redesign candidate changed")
        old,_=homestead.plot_sets(profile)
        for p in old-{tuple(t) for t in d["tiles"]}:profile.data["retiring"][f"{p[0]},{p[1]}"]={"status":"wait_for_harvest","date":life.date_key(s)}
        profile.data["retiring"]["redesign:"+life.date_key(s)]=True
        profile.data["beds"]=[d]
        profile.dirty=True
        profile.flush(s)
        audit.emit("design_plan",s,{"new_bed":d,"old_plots":sorted(old),"policy":"Harvest living crops first; restore empty soil only"},full=True,action="redesign",outcome="planned")
        return "planned"
    if kind=="plan_bed":
        profile=knowledge.ACTIVE
        if not profile or not profile.check(s):raise NavigationStop("Knowledge profile unavailable")
        if homestead.candidate_beds(s,Grid.parse(s),plots_from(s),profile)!=d:raise NavigationStop("Bed changed")
        profile.data["beds"].append(d)
        profile.dirty=True
        profile.flush(s)
        audit.emit("design_plan",s,{"kind":"persistent_crop_bed",**d},full=True,action="plan_bed",outcome="planned")
        print("FARM BLUEPRINT RESERVED:",d,flush=True)
        return "planned"
    if kind=="travel":
        if opt.objective=="night" and d["goal"]=="FarmHouse" and s.get("decisionVersion")==1:
            worldtravel.travel(s,d["goal"],d.get("avoid_edges",()),home_recovery=True)
        else:
            worldtravel.travel(s,d["goal"],d.get("avoid_edges",()))
        return "confirmed" if lease.state().get("location")==d["goal"] else "unconfirmed"
    if kind=="recover":
        ctl=journey.TravelController(lease.driver,wait_for_arm(s,lease.driver))
        ctl.home_only=True
        ctl.deadline=time.monotonic()+160
        group=[q for q in journey.targets_from(ctl.current()) if q.kind=="door" and q.destination=="FarmHouse"]
        if not group:raise NavigationStop("No live farmhouse approach")
        ctl.approach_group(group)
        return "confirmed"
    if kind in ("explore","approach"):
        armed=wait_for_arm(s,lease.driver)
        ctl=journey.TravelController(lease.driver,armed)
        ctl.home_only=daily.active(s)
        blocked=agency.route_edges(armed)
        if kind=="approach":
            x,y=d["target"]
            blocked|={((x+dx,y+dy),(x,y)) for dx,dy in agency.DIRECTIONS}
        result=ctl.go(tuple(d["tile"]),blocked)
        if kind=="approach":
            after=lease.state()
            atlas.note_approach(s,knowledge.ACTIVE,tuple(d["target"]),tile_of(after),result.startswith("arrived"),tuple(d["tile"]))
        return "confirmed" if result.startswith("arrived") else "blocked"
    if kind=="mine_native":
        return minecontrol.perform(lease,s,d)
    if kind=="mine_move":
        return minecontrol.move(lease,s,d)
    if kind=="life":
        a=life.Action(**{**d,"tile":tuple(d["tile"])})
        if a.name=="talk" and s.get("betaVersion"):return gameplay_routines.talk(lease,s,a)
        if a.name=="clear" and daily.active(s):return daily.clear_continuously(lease,s,a)
        return life.perform(s,a,True)
    if kind in ("farm","layout"):
        g=Grid.parse(s)
        plots=plots_from(s)
        with Memory(s,audit.memory_db(agent.DATA_DIR/"memory.sqlite3")) as mem:
            mem.observe(s,plots)
            hint=mem.summary(s)
            if knowledge.ACTIVE and s.get("estateVersion")==1:
                plan=homestead.farm_plan(s,g,plots,hint,knowledge.ACTIVE)
            elif kind=="layout":
                plan,aisle=design.rectangle_plan(s,g,plots,hint)
                audit.emit("design_plan",s,{"kind":"crop_blueprint","tiles":plan.new_tiles,"aisle":aisle,"reason":plan.reason,"seed":plan.seed},full=True,action="farm_layout")
            else:plan=lr.build_plan(s,g,plots,hint)
            result=lr.run(s,g,plots,plan,mem,hint,"observer_"+kind)
        audit.emit("farm_result",lease.state(),result or {},full=True,action=kind,outcome=(result or {}).get("status","unknown"))
        phase_meta["farm_counts"]=(result or {}).get("counts",{})
        return (result or {}).get("status","unconfirmed")
    if kind=="building_plan":
        # Model selects project from actual catalog and observed affordability.
        choices=[Option("project:"+p["name"],"blueprint","Evaluate building use, cost, required materials and reserved footprint",
            p,50 if not p["gold_missing"] and not p["materials_missing"] else 20) for p in d["projects"]]
        choices.append(Option("defer","defer","Save money and materials",{},35))
        selected,_=decision(s,choices,history,"farm_development")
        if selected.kind=="defer":return "deferred"
        p=selected.data
        live=lease.state(passive=True)
        if not live.get("ready") or live.get("location")!=s.get("location") or life.date_key(live)!=life.date_key(s):return "deferred"
        s=live
        site=design.building_site(s,p)
        detail={"project":p,"site":None,"execution":"planning_only; construction menu not implemented"}
        if site:
            origin,footprint,aisle=site
            detail.update(site=origin,footprint=sorted(footprint),aisle=sorted(aisle))
        audit.emit("design_plan",s,detail,full=True,action="building_blueprint",outcome="planned" if site else "no_site")
        phase_meta["blueprint"]=detail
        history.append({"project":p["name"],"goal":"Self-chosen project","requirements":p,"site":detail["site"],"date":audit.stamp(s)})
        return "planned" if site else "no_site"
    if kind=="sleep":
        bed=journey.choose_target(s,("bed",),"FarmHouse")
        ctl=journey.TravelController(lease.driver,wait_for_arm(s,lease.driver))
        ctl.home_only=True
        sent=set()
        def shipping_menu(a):
            menu=a.get("autoMenu") or {}
            if menu.get("kind")=="level_up":
                menu_cycle(lease,a,history)
                return
            if menu.get("kind")!="shipping" or not menu.get("ready") or menu.get("token") in sent:return
            _,ok=(menu_progress if a.get("projectVersion") else native_menu)(lease,a,"shipping_ok")
            if ok:sent.add(menu["token"])
        def sleep_answer(a):
            after,ok=native_menu(lease,a,"sleep_resume")
            if a.get("decisionVersion")==1:
                if lease.sleep_transition.pending:
                    return
                if not ok:raise NavigationStop("Native sleep response rejected")
                return
            if after.get("sleepPrompt") is True and (after.get("autoMenu") or {}).get("token")== (a.get("autoMenu") or {}).get("token"):
                after,ok=native_menu(lease,after,"sleep_resume",{"method":"keyboard"})
                if after.get("sleepPrompt") is True and (after.get("autoMenu") or {}).get("token")== (a.get("autoMenu") or {}).get("token") and s.get("betaVersion"):
                    after,ok=native_menu(lease,after,"sleep_resume",{"method":"sleep_native"})
            if not ok or after.get("sleepPrompt") is True:raise NavigationStop("Native sleep response still unconfirmed")
        if daily.active(s):result=ctl.sleep(bed,shipping_menu,sleep_answer)
        else:result=ctl.sleep(bed,shipping_menu)
        if result=="pending_save":return "pending_save"
        a=lease.state()
        if life.date_key(a)==life.date_key(s) or (a.get("lastSaved") or {}).get("date")!=life.date_key(a):
            raise NavigationStop("Night did not produce a verified new-day save")
        return "confirmed"
    if kind=="wait":
        if s.get("decisionVersion")==1:
            time.sleep(.35)
            lease.state(passive=True)
            return "observed"
        if s.get("farmFirstVersion") and s["location"].startswith("UndergroundMine"):
            # Never wait a full game tick under live mine threat.
            time.sleep(.2)
            lease.state(passive=True)
            return "observed"
        if s.get("betaVersion"):
            gameplay_routines.anticipate(s,knowledge.ACTIVE)
            # Never block the live controller on optional knowledge
            # summarization or speculative background LLM planning.
            if not s.get("repairVersion"):gameplay_routines.idle_plan(s,knowledge.ACTIVE,history,decision)
        until=time.monotonic()+12
        while time.monotonic()<until:
            new=lease.state()
            if not new.get("ready") or new.get("time")!=s.get("time"):break
            time.sleep(.3)
        return "observed"
    return "unsupported"

