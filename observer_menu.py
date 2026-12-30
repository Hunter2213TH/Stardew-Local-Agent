"""Observer subsystem: menu. """
from __future__ import annotations
import json
import time
import uuid
from collections import Counter
import homestead
import knowledge
import daily
import gameplay_routines
import mission_runtime as mr
import agent
import audit
import autonomy_context as ac
import life
import manager as m
from navigation import NavigationStop
from navigation import ObservationInterrupted

from observer_types import Option
from observer_planning import decision
import cognitive
import farmfirst
import strategy
import world_model

MENU_PROGRESS={}
def menu_fingerprint(s):
    m=s.get("autoMenu") or {}
    key=(s.get("session"),life.date_key(s),s.get("menu"),m.get("token"),m.get("kind"),m.get("skill"),m.get("level"),m.get("profession"),m.get("page"))
    if s.get("coordinationVersion")==1 and m.get("kind")=="level_up":
        b=m.get("okBounds") or {}
        return key+(bool(m.get("ready")),bool(m.get("okVisible")),tuple(b.get(k) for k in ("x","y","w","h")))
    return key
def menu_progress(lease,s,action,extra=None):
    key=menu_fingerprint(s)
    row=MENU_PROGRESS.setdefault(key,{"attempts":0,"reported":False})
    if len(MENU_PROGRESS)>256:
        for k in list(MENU_PROGRESS)[:100]:
            if k!=key:MENU_PROGRESS.pop(k,None)
    modern=s.get("nativeTaskVersion")==1 and action=="level_up_ok"
    methods=("hover_click","gamepad_submit","native_click","keyboard","click") if modern else ("click","keyboard")
    if modern and s.get("coordinationVersion")==1:
        if (s.get("autoMenu") or {}).get("ready") is not True:
            time.sleep(.15)
            return s,False
        methods=("hover_click","click","native_click","gamepad_submit","keyboard")
    limit=len(methods)
    if modern and row["attempts"]>=limit and row.get("retry_round",0)<1 and time.monotonic()-row.get("last_try",0)>=30 and (s.get("autoMenu") or {}).get("ready"):
        row.update(attempts=0,reported=False,retry_round=1)
        audit.emit("menu_retry_window",s,{"action":action,"fingerprint":key},action=action,outcome="retry")
    if row["attempts"]>=limit:
        if not row["reported"]:
            row["reported"]=True
            audit.emit("menu_progress",s,{"fingerprint":key,"reason":"Bounded distinct inputs without visible progress; wait for state change" if modern else "Two distinct inputs without visible progress; wait for state change"},
                action=action,outcome="blocked_menu")
            print("BLOCKED_MENU:",s.get("menu"),"waiting for actual menu change; connection retained",flush=True)
        time.sleep(.6)
        return s,False
    method=methods[row["attempts"]] if modern else "keyboard" if action in ("level_up_ok","shipping_ok") and row["attempts"]==1 else "click"
    if row["attempts"] and action not in ("level_up_ok","shipping_ok"):
        row["attempts"]=2
        return s,False
    row["attempts"]+=1
    row["last_try"]=time.monotonic()
    a,ok=native_menu(lease,s,action,{**(extra or {}),"method":method})
    until=time.monotonic()+2
    while ok and menu_fingerprint(a)==key and time.monotonic()<until:
        time.sleep(.15)
        a=lease.state(passive=True)
    changed=menu_fingerprint(a)[:9]!=key[:9] if s.get("coordinationVersion")==1 and modern else menu_fingerprint(a)!=key
    audit.emit("menu_progress",a,{"action":action,"method":method,"attempt":row["attempts"],"input_authorized":ok,"changed":changed},action=action,outcome="verified" if changed else "unchanged")
    return a,changed

def native_menu(lease,s,action,extra=None):
    current=lease.state()
    menu=current.get("autoMenu") or {}
    was=s.get("autoMenu") or {}
    if menu.get("token")!=was.get("token") or current.get("menu")!=s.get("menu") or life.date_key(current)!=life.date_key(s):
        raise ObservationInterrupted("Menu changed before decision; reobserve")
    if action.startswith("level_up") and (menu.get("skill"),menu.get("level"),menu.get("profession"))!=(was.get("skill"),was.get("level"),was.get("profession")):
        raise ObservationInterrupted("Level Up changed before input; reobserve")
    if (menu.get("text"),menu.get("page"),menu.get("question"),menu.get("options"))!=(was.get("text"),was.get("page"),was.get("question"),was.get("options")) or current.get("money")!=s.get("money"):
        raise ObservationInterrupted("Menu page or quote changed before input; reobserve")
    ident=uuid.uuid4().hex
    payload={"id":ident,"run":lease.run,"session":lease.session,"source":current["location"],"date":life.date_key(current),
             "action":action,"menuToken":menu.get("token"),"expiresAt":agent.unix_ms()+2500,**(extra or {})}
    if action.startswith("level_up") and current.get("projectVersion"):payload.update(skill=menu.get("skill"),level=menu.get("level"))
    end=time.monotonic()+5
    transition=getattr(lease,"sleep_transition",None) if current.get("decisionVersion")==1 and action=="sleep_resume" else None
    if transition is not None:
        if not transition.submit(current):
            return current,False
        if transition.attempts==2:
            payload["method"]="keyboard"
    audit.emit("menu_before",current,payload,full=True,action=action)
    try:
        ac.atomic(ac.MENU,payload)
        while time.monotonic()<end:
            a=lease.state()
            for ack in (a.get("autoMenuStatus") or {},a.get("lifeStatus") or {}):
                if ack.get("id")==ident:
                    if ack.get("phase")=="rejected":
                        if transition is not None:transition.reject()
                        audit.emit("menu_after",a,ack,full=True,action=action,outcome="rejected")
                        print(f"MENU REJECTED {action}: {ack.get('reason','unknown')}",flush=True)
                        return a,False
                    if ack.get("phase")=="authorized":
                        if transition is not None:
                            audit.emit("menu_after",a,ack,full=True,action=action,outcome="native_input_authorized")
                            audit.emit("sleep_yes_ack",current,{"attempt":transition.attempts,
                                "native_ack":"authorized","save_still_pending":True},action="sleep",outcome="authorized")
                            return a,True
                        # Allow game UI transition and refresh world data.
                        time.sleep(.4 if action in ("buy_seed","store_held") else .8)
                        a=lease.state()
                        audit.emit("menu_after",a,ack,full=True,action=action,outcome="native_input_authorized")
                        return a,True
            time.sleep(.08)
        audit.emit("menu_after",lease.last,{"reason":"No matching acknowledgement"},full=True,action=action,outcome="unconfirmed")
        return lease.last,False
    finally:
        try:ac.MENU.unlink(missing_ok=True)
        except OSError:pass

def resumable_state(s):
    if not s:return False
    if s.get("ready"):return True
    if daily.active(s) and (s.get("fishing") or {}).get("active") is True:return bool(s.get("saveKey") and s.get("health",0)>0)
    menu=s.get("autoMenu") or {}
    return bool(s.get("menuVersion")==2 and s.get("menuResume") is True and s.get("saveKey") and
        s.get("health",0)>0 and menu.get("kind") in ("dialogue","shop","letter","shipping","quest_board","fishing","pet_name","level_up","mine_elevator","aux_menu") and type(menu.get("token")) is int)


def seed_total(s):
    inventory=s.get("inventory",[])
    if s.get("menuVersion")==2 and all(isinstance(i,dict) and "kind" in i for i in inventory):
        return sum(i.get("count",0) for i in inventory if i.get("kind")=="seed")
    return sum(i["count"] for i in s.get("toolbar",[]) if i and i.get("kind")=="seed")


def held_item(s):
    menu=s.get("autoMenu") or {}
    h=menu.get("held")
    if menu.get("kind")!="shop" or not isinstance(h,dict):return None
    if not isinstance(h.get("id"),str) or type(h.get("count")) is not int or h["count"]<=0:
        raise NavigationStop("Unreadable shop held item")
    return h


def shop_total(s,ident):
    held=held_item(s)
    return life.count_item(s,ident)+(held["count"] if held and held["id"]==ident else 0)


def store_held(lease,s):
    """No new purchase until the real held item is safely in the inventory."""
    menu=s.get("autoMenu") or {}
    if menu.get("heldKnown") is not True:
        raise NavigationStop("Shop cursor item cannot be verified")
    held=held_item(s)
    if held is None:return s
    slot=menu.get("storeSlot")
    if not isinstance(slot,dict) or type(slot.get("index")) is not int or slot["index"]<0:
        raise NavigationStop("Held item has no verified empty or compatible inventory slot; no selling/dropping")
    ident=held["id"]
    qty=held["count"]
    a,ok=native_menu(lease,s,"store_held",{"slot":slot["index"],"itemId":ident,"count":qty,"money":s["money"]})
    remaining=held_item(a)
    left=remaining["count"] if remaining and remaining["id"]==ident else 0
    moved=qty-left
    ready_cursor=(a.get("menu")!="ShopMenu" or (a.get("autoMenu") or {}).get("heldKnown") is True)
    verified=(ok and ready_cursor and a.get("money")==s["money"] and moved==qty and remaining is None
        and life.count_item(a,ident)-life.count_item(s,ident)==qty)
    audit.emit("inventory_store",a,{"item":ident,"count":qty,"slot":slot["index"],"verified":verified},full=True,action="store_held",outcome="confirmed" if verified else "unconfirmed")
    if not verified:
        raise NavigationStop("Inventory placement unconfirmed; don't buy or click another slot blindly")
    print(f"INVENTORY STORED: {ident} x{qty} -> slot {slot['index']+1}",flush=True)
    return a


def shop_options(s,spent):
    out=[]
    reserve=0
    existing=strategy.seed_count(s) if s.get("cognitiveVersion")==1 else seed_total(s)
    menu=s.get("autoMenu") or {}
    if s.get("menuVersion")==2 and (menu.get("heldKnown") is not True or held_item(s)):
        return []
    if existing<12 and spent<12:
        for o in s.get("shop") or []:
            if not isinstance(o,dict):continue
            if s.get("menuVersion")==2 and o.get("canStore") is not True:continue
            if not m.season_safe({"seedInfo":o.get("seedInfo")},s):continue
            price=o.get("price")
            if type(price) is not int or price<=0 or price>s["money"] or type(o.get("stock")) is not int or o["stock"]<=0 or not isinstance(o.get("id"),str):continue
            reserve=homestead.cash_reserve(s,o) if s.get("estateVersion")==1 else 0
            if s.get("strategyVersion") and knowledge.ACTIVE:
                reserve=max(reserve,strategy.purchase_reserve(s,knowledge.ACTIVE))
            if s["money"]-price<reserve:continue
            out.append(Option("buy:"+str(o["row"]),"buy","Evaluate seed growth time, cost, season, gold remaining and planting capacity",
                {"offer":o,"reserve":reserve,"balance_after":s["money"]-price,"seed_count":existing,"days_remaining":28-s["day"],
                "base_sale_price":(o.get("seedInfo") or {}).get("baseSalePrice"),"growth_days":(o.get("seedInfo") or {}).get("baseDays"),
                "regrow_days":(o.get("seedInfo") or {}).get("regrowDays")},60))
    if daily.active(s) and knowledge.ACTIVE and knowledge.ACTIVE.data["romance"].get("target") and not life.count_item(s,"(O)458"):
        rel=life.relation(s,knowledge.ACTIVE.data["romance"]["target"])
        if rel.get("status")=="Friendly" and (rel.get("points") or 0)>=2000:
            for offer in s.get("shop") or []:
                if offer.get("id")=="(O)458" and offer.get("canStore") is True and type(offer.get("price")) is int and 0<offer["price"]<=s["money"]-homestead.cash_reserve(s) and offer.get("stock",
                    0)>0:
                    out.append(Option("buy_bouquet","buy","Evaluate the real bouquet price and self-selected relationship",{"offer":offer,"reserve":homestead.cash_reserve(s)},66))
    out.append(Option("leave","close","Keep remaining money; stop shopping",{},30))
    return out

# Keep question decisions across reconnects in the same live game session.
# Response IDs are observed, never invented. A missing acknowledgement is
# uncertain, so it is quarantined instead of sending duplicate input.
NPC_QUESTIONS={}
UNSUPPORTED_MENUS=set()
SHIPPING_SENT=set()
NPC_METHODS=("verified_hover","selected_submit","gamepad_submit","keyboard","enter")
def question_identity(s):
    m=s.get("autoMenu") or {}
    return (s.get("session"),s.get("saveKey"),life.date_key(s),m.get("token"),m.get("page"),
            m.get("speaker"),m.get("text"),tuple((r.get("key"),r.get("index"),r.get("text")) for r in m.get("options") or []))

def nonspending_npc_question(s):
    m=s.get("autoMenu") or {}
    return ((m.get("socialQuestion") is True and isinstance(m.get("speaker"),str) or m.get("eventQuestion") is True)
            and m.get("question") is True and not s.get("projectPrompt") and bool(m.get("options")))

def npc_answer_ready(s):
    m=s.get("autoMenu") or {}
    if m.get("transitioning") is True:return False
    if "answerReady" in m:return m["answerReady"] is True
    # Only used for older synthetic/test observations; the 1.2.1 bridge
    # publishes answerReady from the actual native dialogue state.
    typed=m.get("typing")
    text=m.get("text")
    return type(typed) is not int or not isinstance(text,str) or typed>=max(0,len(text)-1)

def answer_npc_question(lease,s,history,opts):
    identity=question_identity(s)
    m=s["autoMenu"]
    row=NPC_QUESTIONS.get(identity)
    if row is None:
        opt,ans=decision(s,opts,history,"dialogue")
        row={"answer":opt.data["answer"],"reason":ans.get("reason",""),"attempts":[],"uncertain":False,"notified":False}
        NPC_QUESTIONS[identity]=row
        while len(NPC_QUESTIONS)>96:NPC_QUESTIONS.pop(next(iter(NPC_QUESTIONS)))
    if row["uncertain"] or len(row["attempts"])>=len(NPC_METHODS):
        if not row["notified"]:
            row["notified"]=True
            audit.emit("dialogue_recovery",s,{"answer":row["answer"],"methods":row["attempts"],"reason":"Native question remains open; keeping lease, observing without more input"},
                full=True,action="answer",outcome="deferred")
            print("NPC question still open; observing instead of reconnecting or repeating input. F9 remains available.",flush=True)
        time.sleep(.8)
        return False
    if row["answer"] not in {o.data.get("answer") for o in opts}:return False
    # Refresh after model inference: the old snapshot may be mid-typewriter.
    if not npc_answer_ready(s):
        until=time.monotonic()+8
        while time.monotonic()<until:
            time.sleep(.10)
            s=lease.state(passive=True)
            if question_identity(s)!=identity:
                NPC_QUESTIONS.pop(identity,None)
                return True
            if npc_answer_ready(s):break
        if not npc_answer_ready(s):return False
        m=s["autoMenu"]
    method=NPC_METHODS[len(row["attempts"])]
    row["attempts"].append(method)
    prior_ack=(s.get("autoMenuStatus") or {}).get("id")
    # Mark uncertain before writing in case transport breaks during input.
    row["uncertain"]=True
    try:
        a,ok=native_menu(lease,s,"answer",{"answer":row["answer"],"text":m.get("text",""),"page":m.get("page"),"method":method})
    except ObservationInterrupted as exc:
        # These two messages are thrown before native_menu writes any
        # request. A changed question is not a bridge disconnect.
        if str(exc) in ("Menu changed before decision; reobserve","Menu page or quote changed before input; reobserve"):
            NPC_QUESTIONS.pop(identity,None)
            return True
        raise
    # Observe a second time to allow a real menu animation to finish. Never
    # treat changing selectedResponse or typing alone as a confirmed answer.
    if question_identity(a)==identity and ok:
        until=time.monotonic()+1.4
        while time.monotonic()<until:
            time.sleep(.12)
            a=lease.state(passive=True)
            if question_identity(a)!=identity:break
    changed=question_identity(a)!=identity
    ack=a.get("autoMenuStatus") or {}
    definite_rejection=not ok and ack.get("id") and ack.get("id")!=prior_ack and ack.get("phase")=="rejected"
    # Only a confirmed acknowledgement or definite rejection allows a
    # different UI method on the same still-visible non-spending question.
    row["uncertain"]=not (ok or definite_rejection or changed)
    audit.emit("dialogue_result",a,{"answer":row["answer"],"method":method,"changed":changed,"native_ack":ok,"uncertain":row["uncertain"],
        "typing_before":m.get("typing"),"answer_ready":m.get("answerReady"),"selected_after":(a.get("autoMenu") or {}).get("selected"),
        "layout":m.get("responseLayout"),"native_reason":ack.get("reason")},full=True,action="answer",outcome="confirmed" if ok and changed else "unconfirmed")
    if changed:
        if ok:gameplay_routines.record_response(s,a,knowledge.ACTIVE,row["answer"],row["reason"],method)
        NPC_QUESTIONS.pop(identity,None)
        return True
    return False

def shop_step(lease,s,menu,bought,history):
    if s.get("menuVersion")==2:
        if menu.get("heldKnown") is not True:raise NavigationStop("Shop held item state unknown")
        if held_item(s):
            store_held(lease,s)
            return bought
    opts=shop_options(s,bought)
    if not opts:raise NavigationStop("Shop cannot safely buy or close while holding an item")
    pick=None
    if s.get("strategyVersion") and knowledge.ACTIVE:
        pick=cognitive.shop_pick(s,knowledge.ACTIVE,opts,history,decision) if s.get("cognitiveVersion")==1 else strategy.shop_pick(s,knowledge.ACTIVE,opts)
    opt=pick if pick is not None else decision(s,opts,history,"shop_budget")[0]
    if opt.kind=="close":
        a,ok=native_menu(lease,s,"close_shop")
        if not ok:raise NavigationStop("Native close shop not confirmed")
        if s.get("strategyVersion") and knowledge.ACTIVE and a.get("menu")!="ShopMenu":
            if s.get("cognitiveVersion")==1:
                reason=cognitive.shop_close_reason(s,knowledge.ACTIVE,opts)
                if reason!="seed_target_reached":cognitive.shop_blocked(a,knowledge.ACTIVE,reason)
            else:reason="Seed target reached or no further eligible offer"
            strategy.shop_closed(a,knowledge.ACTIVE,reason)
    else:
        offer=opt.data["offer"]
        a,ok=native_menu(lease,s,"buy_bouquet" if offer["id"]=="(O)458" else "buy_seed",{"row":offer["row"],"itemId":offer["id"],
            "price":offer["price"],"maxSpend":offer["price"],"reserve":opt.data["reserve"],"money":s["money"]})
        debited=s["money"]-a["money"]==offer["price"]
        acquired=shop_total(a,offer["id"])-shop_total(s,offer["id"])==1
        paid=ok and debited and acquired
        audit.emit("purchase_observed",a,{"offer":offer,"gold_before":s["money"],"gold_after":a["money"],"held":held_item(a)},full=True,action="buy_seed",outcome="paid" if paid else "unconfirmed")
        # A paid purchase can be held at the cursor instead of already
        # in the inventory. Resume placement before any more spending.
        if s.get("menuVersion")==2 and held_item(a):
            a=store_held(lease,a)
        verified=paid and life.count_item(a,offer["id"])-life.count_item(s,offer["id"])==1 and a["money"]==s["money"]-offer["price"]
        audit.emit("transaction_result",a,{"offer":offer,"gold_before":s["money"],"gold_after":a["money"]},full=True,action="buy_seed",outcome="confirmed" if verified else "unconfirmed")
        if not verified:raise NavigationStop("Purchase result unconfirmed; don't replay")
        print(f"BUY CONFIRMED: {offer['id']} x1 for {offer['price']}g",flush=True)
        bought+=1
        if s.get("cognitiveVersion")==1 and knowledge.ACTIVE:
            cognitive.purchase_record(a,knowledge.ACTIVE,offer)
    return bought

def letter_step(lease,s,menu,history,phase_meta):
    if mr.enabled(s) and knowledge.ACTIVE:
        world_model.record_letter(s,knowledge.ACTIVE,menu)
        phase_meta["mail_read"]=True
    page=menu.get("page")
    if menu.get("pagesKnown") is not True or type(page) is not int:
        raise NavigationStop("Letter page layout unavailable")
    if menu.get("canNext"):
        a,ok=native_menu(lease,s,"letter_next",{"page":page})
        if not ok:raise NavigationStop("Letter page advance unavailable")
        return
    attachments=menu.get("attachments") or []
    if menu.get("attachmentsKnown") is not True:
        raise NavigationStop("Letter attachment data unknown; will not discard")
    if attachments:
        item=next((i for i in attachments if i.get("canStore") is True),None)
        if not item:raise NavigationStop("Letter has unclaimed items but no verified inventory space")
        a,ok=native_menu(lease,s,"letter_claim",{"page":page,"index":item["index"],"itemId":item["id"],"count":item["count"]})
        verified=ok and life.count_item(a,item["id"])-life.count_item(s,item["id"])==item["count"]
        audit.emit("letter_attachment",a,item,full=True,action="letter_claim",outcome="confirmed" if verified else "unconfirmed")
        if not verified:raise NavigationStop("Letter attachment claim unconfirmed; do not blindly repeat")
        print(f"LETTER ITEM STORED: {item['id']} x{item['count']}",flush=True)
        return
    if menu.get("canAccept"):
        opts=[Option("accept_letter_quest","accept","Accept the actual available quest from this letter; no purchase",{"quest":menu.get("quest")},60)]
        opt,_=decision(s,opts,history,"letter_quest")
        a,ok=native_menu(lease,s,"letter_accept",{"page":page,"questId":opt.data["quest"]})
        if not ok:raise NavigationStop("Letter quest acceptance unavailable")
        changed=(a.get("autoMenu") or {}).get("quest")!=menu.get("quest") or a.get("menu")!=s.get("menu")
        audit.emit("letter_quest_result",a,{"quest":menu.get("quest"),"changed":changed},full=True,action="letter_accept",outcome="native_input_authorized" if changed else "unconfirmed")
        if not changed:raise NavigationStop("Letter quest result not confirmed")
        return
    if menu.get("canClose"):
        _,ok=native_menu(lease,s,"letter_close",{"page":page})
        if not ok:raise NavigationStop("Letter close unavailable")
        print("LETTER READ",flush=True)
        return
    raise NavigationStop("Letter not ready to close; attachments or quest not verified")

def menu_cycle(lease,s,history,phase_meta=None):
    if phase_meta is None:phase_meta={}
    bought=0
    seen=Counter()
    for _ in range(80):
        s=lease.state()
        menu=s.get("autoMenu") or {}
        kind=menu.get("kind")
        if kind=="dialogue" and isinstance(menu.get("speaker"),str) and menu.get("text"):phase_meta["conversation_speaker"]=menu["speaker"]
        if s.get("ready"):return
        if not s.get("menu"):
            time.sleep(.3)
            continue
        sig=(menu.get("token"),menu.get("text"),menu.get("typing"),kind,menu.get("page"),
             json.dumps(menu.get("held"),sort_keys=True),json.dumps(menu.get("attachments"),sort_keys=True),menu.get("quest"))
        if kind=="shop":
            phase_meta["shop_opened"]=True
            # The same shop menu remains open across successful purchases.
            # Treat actual gold/seed changes as progress, not a stuck menu.
            sig+=(s.get("money"),seed_total(s))
        if kind in ("level_up","mine_elevator","aux_menu"):
            control_sig=sig+(menu.get("ready"),menu.get("profession"),json.dumps(menu.get("choices"),sort_keys=True))
            if seen[control_sig]>=3:
                audit.emit("menu_observing",s,{"kind":kind,"reason":"Native control unchanged after three attempts; resample menu"},outcome="deferred")
                time.sleep(.8)
                return
            if menu.get("ready") or kind=="mine_elevator":seen[control_sig]+=1
        if kind=="aux_menu":
            if menu.get("ready"):
                _,ok=native_menu(lease,s,"close_aux")
                if not ok:return
                continue
            time.sleep(.3)
            return
        if kind=="level_up":
            if not menu.get("ready"):
                time.sleep(.4)
                continue
            if menu.get("profession"):
                values=menu.get("choices",[])
                if not values:return
                # Prefer the verified left option; specialist may refine policy in future.
                if s.get("projectVersion"):
                    if MENU_PROGRESS.get(menu_fingerprint(s),{}).get("attempts",0)>=1:
                        time.sleep(.5)
                        return
                    opts=[Option("profession:"+str(v["id"]),"profession","Select one live profession ID; prefer farm development where known",v,50) for v in values]
                    try:picked,_=decision(s,opts,history,"farm_development",planning={"skill":menu.get("skill"),"level":menu.get("level"),"available_professions":values})
                    except NavigationStop:
                        audit.emit("menu_progress",s,{"reason":"Profession context is not yet available"},action="profession",outcome="observing")
                        time.sleep(.5)
                        return
                    _,ok=menu_progress(lease,s,"level_up_profession",{"profession":picked.data["id"]})
                else:_,ok=native_menu(lease,s,"level_up_profession",{"profession":values[0]["id"]})
            else:_,ok=(menu_progress if s.get("projectVersion") else native_menu)(lease,s,"level_up_ok")
            if not ok:
                time.sleep(.5)
                return
            continue
        if kind=="mine_elevator":
            floors=menu.get("floors",[])
            if not floors:return
            floor=max(floors)
            if s.get("farmFirstVersion") and not farmfirst.can_start_mine(s,knowledge.ACTIVE):
                if 0 not in floors:
                    audit.emit("menu_observing",s,{"kind":kind,"reason":"No verified ground floor option; no descent allowed"},outcome="deferred")
                    return
                floor=0
            _,ok=native_menu(lease,s,"mine_elevator_floor",{"floor":floor})
            if not ok:return
            continue
        if kind=="shipping" and not menu.get("ready"):
            time.sleep(.5)
            continue
        seen[sig]+=1
        if kind=="dialogue" and nonspending_npc_question(s):
            gameplay_routines.record_dialogue(s,knowledge.ACTIVE)
            if menu.get("transitioning"):
                time.sleep(.3)
                return
            keys=[r.get("key") for r in menu["options"] if isinstance(r.get("key"),str)]
            choices=[Option("answer:"+str(r.get("index")),"answer","Choose a live NPC response consistent with your goals and relationship",
                {"answer":r["key"],"text":r.get("text"),"question":menu.get("text"),"speaker":menu.get("speaker")},40)
                for r in menu["options"] if isinstance(r.get("key"),str) and keys.count(r["key"])==1]
            if choices:
                if not answer_npc_question(lease,s,history,choices):return
                continue
        if seen[sig]>8:
            if s.get("modularVersion"):
                audit.emit("menu_observing",s,{"kind":kind,"reason":"Unchanged menu; retain lease, avoid blind repeated input"},full=False,outcome="deferred")
                time.sleep(.8)
                return
            raise NavigationStop("Repeated unchanged menu; no blind input")
        if kind=="pet_name":
            name=menu.get("name")
            if not isinstance(name,str) or not name.strip():raise NavigationStop("Pet name not available in native menu")
            a,ok=native_menu(lease,s,"pet_name",{"name":name})
            if not ok or (a.get("autoMenu") or {}).get("kind")=="pet_name":raise NavigationStop("Pet name confirmation not verified")
            audit.emit("pet_adoption",a,{"name":name},full=True,action="pet_name",outcome="menu_confirmed")
            continue
        if kind=="fishing":
            daily.fish_continue(lease,s)
            return
        if kind=="quest_board":
            phase_meta["quest_board_inspected"]=True
            if menu.get("canAccept") and menu.get("quest"):
                opts=[Option("accept","accept","Accept this actual posted quest after checking feasibility",{"quest":menu.get("quest"),
                    "title":menu.get("title"),"objective":menu.get("objective"),"type":menu.get("questType")},60),Option("leave","close",
                    "Leave this quest unaccepted",{},30)]
                opt,_=decision(s,opts,history,"quest_board")
                if opt.kind=="accept":
                    a,ok=native_menu(lease,s,"quest_board_accept",{"questId":menu["quest"]})
                    if not ok:raise NavigationStop("Board quest action unavailable")
                    audit.emit("quest_board_result",a,{"quest":menu["quest"],"observed":any(q.get("id")==menu["quest"] for q in life.rows(life.world(a,
                        fresh=False),"quests"))},full=True,action="quest_board")
                    if (a.get("autoMenu") or {}).get("canAccept"):raise NavigationStop("Quest still appears unaccepted")
                    continue
            if menu.get("canClose"):
                _,ok=native_menu(lease,s,"quest_board_close")
                if not ok:raise NavigationStop("Board close not confirmed")
                continue
            time.sleep(.2)
            continue
        if kind=="shop":
            bought=shop_step(lease,s,menu,bought,history)
        elif kind=="dialogue":
            if isinstance(menu.get("speaker"),str) and menu.get("text"):phase_meta["conversation_speaker"]=menu["speaker"]
            if s.get("betaVersion"):gameplay_routines.record_dialogue(s,knowledge.ACTIVE)
            if menu.get("transitioning"):
                time.sleep(.4)
                continue
            if menu.get("question") is False and menu.get("questionKnown") is True:
                if menu.get("advanceReady") is False:
                    time.sleep(.25)
                    continue
                # Prefer a click, try the native action key on a later still
                # unchanged page. Empty text is valid during some game popups.
                method="click" if seen[sig]%2 else "key"
                after,ok=native_menu(lease,s,"advance",{"text":menu.get("text") or "","page":menu.get("page"),"method":method})
                if not ok:
                    if seen[sig]>=4:raise NavigationStop("Dialogue advance unavailable after bounded native attempts")
                    time.sleep(.25)
                else:
                    nxt=after.get("autoMenu") or {}
                    if (nxt.get("token"),nxt.get("text"),nxt.get("page"))!=(menu.get("token"),menu.get("text"),menu.get("page")):
                        print("DIALOGUE ADVANCED",flush=True)
                continue
            if daily.active(s) and menu.get("key")=="Eat":
                a,ok=native_menu(lease,s,"eat_yes")
                if not ok:
                    _,declined=native_menu(lease,s,"eat_no")
                    if not declined:raise NavigationStop("Actual food prompt could not be verified")
                continue
            if daily.active(s) and str(menu.get("key") or "").split(" ")[0]=="ExitMine":
                method=("auto","enter","mine_native")[(seen[sig]-1)%3]
                a,ok=native_menu(lease,s,"exit_mine",{"method":method}) if s.get("farmFirstVersion") else native_menu(lease,s,"exit_mine")
                if not ok:
                    if s.get("farmFirstVersion"):
                        time.sleep(.3)
                        continue
                    raise NavigationStop("Mine exit response not confirmed")
                continue
            if s.get("sleepPrompt") is True and s["location"]=="FarmHouse" and s["time"]>=1800:
                if s.get("decisionVersion")==1:
                    transition=lease.sleep_transition
                    if transition.may_send(s):
                        native_menu(lease,s,"sleep_resume")
                    time.sleep(.25)
                    return
                a,ok=native_menu(lease,s,"sleep_resume")
                if a.get("sleepPrompt") is True and (a.get("autoMenu") or {}).get("token")==menu.get("token"):
                    a,ok=native_menu(lease,a,"sleep_resume",{"method":"keyboard"})
                if a.get("sleepPrompt") is True and (a.get("autoMenu") or {}).get("token")==menu.get("token") and s.get("betaVersion"):
                    a,ok=native_menu(lease,a,"sleep_resume",{"method":"sleep_native"})
                if not ok or a.get("sleepPrompt") is True:raise NavigationStop("Sleep response unconfirmed; reobserve")
                continue
            if menu.get("petEvent") is True and len(menu.get("options") or [])==2:
                responses=menu["options"]
                choices=[Option("adopt:"+str(i),"answer","Accept the native pet adoption" if i==0 else "Decline pet adoption",
                    {"answer":r.get("key"),"text":r.get("text")},65 if i==0 else 30) for i,r in enumerate(responses) if isinstance(r.get("key"),
                    str)]
                if choices:
                    opt,_=decision(s,choices,history,"dialogue")
                    a,ok=native_menu(lease,s,"answer",{"answer":opt.data["answer"],"text":menu.get("text",""),"page":menu.get("page")})
                    if not ok:raise NavigationStop("Pet adoption response not confirmed")
                    continue
            prompt=s.get("projectPrompt")
            cost=s.get("projectCost")
            opts=[]
            if prompt and cost and type(cost.get("gold")) is int and type(cost.get("amount")) is int:
                phase_meta["project_quote"]={"kind":prompt["kind"],"cost":cost,"date":audit.stamp(s),"gold_available":s["money"],
                    "material_available":life.count_item(s,cost.get("material")),"status":"quoted_not_completed"}
                reserve=homestead.cash_reserve(s) if s.get("estateVersion")==1 else 0
                if s["money"]-cost["gold"]>=reserve and (cost["amount"]==0 or life.count_item(s,cost["material"])>=cost["amount"]):
                    opts.append(Option("accept_project","project","Assess live cost, materials, investment value and cash left",
                        {"prompt":prompt,"cost":cost,"reserve":reserve,"quote":menu.get("text")},65))
            for r in menu.get("options") or []:
                key=r.get("key")
                allowed=key in ("No","Leave","Cancel") or (menu.get("key")=="carpenter" and key=="Upgrade") or (
                    (s.get("lastAutonomousNpc") or menu.get("speaker")) and not prompt and menu.get("key") not in ("Sleep","carpenter") and not any(c.isdigit() for c in menu.get("text","")))
                if allowed:opts.append(Option("answer:"+str(r.get("index")),"answer","Choose a live available dialogue response",
                    {"answer":key,"text":r.get("text"),"question":menu.get("text")},25 if key in ("No","Leave","Cancel") else 40))
            if not opts:raise NavigationStop("Unrecognized question or unverifiable cost; cannot safely act")
            opt,_=decision(s,opts,history,"dialogue_or_project" if prompt else "dialogue")
            if opt.kind=="project":
                data=opt.data
                prompt=data["prompt"]
                a,ok=native_menu(lease,s,prompt["kind"],{"questionKey":prompt["key"],"token":prompt["token"],"money":s["money"],
                    "price":data["cost"]["gold"],"maxSpend":data["cost"]["gold"],"reserve":data["reserve"]})
                w1=life.world(s,fresh=False)
                w2=life.world(a,fresh=False)
                verified=ok and ((prompt["kind"]=="bridge_repair" and (w2.get("repairs") or {}).get("beachBridge") is True and (w1.get("repairs") or {}).get("beachBridge") is False) or
                    (prompt["kind"]=="house_upgrade" and type(w2.get("houseUpgradeDays")) is int and w2["houseUpgradeDays"]>0 and w2["houseUpgradeDays"]!=w1.get("houseUpgradeDays")))
                audit.emit("transaction_result",a,{"project":prompt,"quote":data["quote"],"cost":data["cost"]},full=True,action=prompt["kind"],outcome="confirmed" if verified else "unconfirmed")
                if not verified:raise NavigationStop("Project outcome unconfirmed")
                phase_meta["project_quote"]["status"]="verified_game_result"
            else:
                a,ok=native_menu(lease,s,"answer",{"answer":opt.data["answer"],"text":menu.get("text",""),"page":menu.get("page")})
                nxt=a.get("autoMenu") or {}
                changed=(nxt.get("token"),nxt.get("text"),nxt.get("options"))!=(menu.get("token"),menu.get("text"),menu.get("options"))
                audit.emit("dialogue_result",a,{"answer":opt.data["answer"],"changed":changed},full=True,action="answer",outcome="confirmed" if ok and changed else "unconfirmed")
                if not ok or not changed:raise NavigationStop("Native answer result not confirmed; do not repeat")
        elif kind=="letter":
            letter_step(lease,s,menu,history,phase_meta)
        elif kind=="shipping":
            key=(s.get("session"),life.date_key(s),menu.get("token"))
            if key in SHIPPING_SENT:
                time.sleep(.5)
                return
            if menu.get("ready"):
                a,ok=(menu_progress if s.get("projectVersion") else native_menu)(lease,s,"shipping_ok")
                if ok:
                    SHIPPING_SENT.add(key)
                    if len(SHIPPING_SENT)>100:SHIPPING_SENT.clear()
                if not ok:
                    # Ready may change between snapshot and native dispatch.
                    # Observe again; no restart because an animation began.
                    time.sleep(.5)
                    return
            else:time.sleep(.5)
        else:
            key=(s.get("session"),menu.get("token"),kind)
            if key not in UNSUPPORTED_MENUS:
                UNSUPPORTED_MENUS.add(key)
                if len(UNSUPPORTED_MENUS)>100:UNSUPPORTED_MENUS.clear()
                audit.emit("menu_unhandled",s,{"kind":kind,"text":menu.get("text"),"reason":"No verified native action for this menu; preserve connection"},full=True,outcome="deferred")
                print("UI observing unsupported menu:",kind,flush=True)
            time.sleep(.8)
            return
    audit.emit("menu_observing",lease.last,{"reason":"Menu still animating or awaiting verified input"},full=False,outcome="deferred")
    return

