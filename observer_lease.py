"""Observer subsystem: lease. """
from __future__ import annotations
import json
import time
import threading
import gameplay_routines
import reflex
import inference
import executive
import release
import agent
import audit
import autonomy_context as ac
import life
import journey
from navigation import NavigationStop
from memory import save_key

from observer_estate import ESTATE_REQUEST
from night_transition import SleepTransition

class Lease:
    FOCUS_GRACE=3.0
    def __init__(self,s,log,driver,guard=None,run_id=None):
        self.guard=guard
        self.log=log
        self.run=run_id or log.run
        self.session=s["session"]
        self.key=save_key(s)
        self.driver=driver
        self.stop=threading.Event()
        self.ack=threading.Event()
        self.reason=""
        self.last=s
        self.thread=None
        self.end_lock=threading.Lock()
        self.failure={}
        self.renew_error=None
        self.hud_state=("STANDBY","")
        self.reflex_phase=None
        self.sleep_transition=SleepTransition()
    def end(self,why,source="observer",**detail):
        with self.end_lock:
            if not self.reason:
                self.reason=why
                s=self.last or {}
                self.failure={"source":source,"reason":why,"focus":ac.focus_detail(self.driver),
                              "acknowledged":self.ack.is_set(),"publishedAt":s.get("publishedAt"),
                              "bridge_run":s.get("autonomyRun"),"stopped_run":s.get("autonomyStoppedRun"),
                              "armedUntil":s.get("armedUntil"),"renew_error":self.renew_error,**detail}
            self.stop.set()
    def heartbeat(self):
        active=False
        started=time.monotonic()
        last_sample=None
        last_day=None
        missing_since=None
        hud_at=0
        focus_since=None
        renew_failed_since=None
        last_at=float("-inf")
        try:
            while not self.stop.is_set():
                if self.guard:self.guard()
                if not self.driver.foreground():
                    # A momentary Windows foreground-query failure is not a
                    # revoked lease; do not renew or dispatch input while false.
                    focus_since=focus_since or time.monotonic()
                    if time.monotonic()-focus_since>=self.FOCUS_GRACE:
                        self.end("Game lost foreground: "+str(ac.focus_detail(self.driver).get("reason","verification failed")),"heartbeat_focus")
                        break
                    self.stop.wait(.08)
                    continue
                focus_since=None
                s=agent.read_state()
                if not s:
                    missing_since=missing_since or time.monotonic()
                    if time.monotonic()-missing_since>(12.0 if self.sleep_transition.pending else 2.0):
                        self.end("Game state stale","heartbeat_state")
                        break
                    self.stop.wait(.15)
                    continue
                missing_since=None
                if self.guard:self.guard(s)
                if s.get("session")!=self.session or s.get("saveKey")!=self.key:
                    self.end("Game unloaded or different save","heartbeat_session",
                             observed_session=s.get("session"),observed_save=s.get("saveKey"));break
                self.last=s
                if s.get("reflexVersion"):
                    alert=reflex.observe(s)
                    if time.monotonic()-hud_at>=.75:
                        phase,skill=self.hud_state
                        if alert and alert.code in ("menu","fishing","event"):phase,skill="ACTIVE",alert.code.upper()
                        executive.publish(s,self.run,phase,skill,*getattr(self,"hud_detail",("","")))
                        hud_at=time.monotonic()
                if s.get("autonomyStoppedRun")==self.run:
                    self.end("F9 or bridge revoked the run","heartbeat_revoked")
                    break
                if s.get("autonomyRun")==self.run:active=True
                elif active or time.monotonic()-started>12:
                    self.end("Observer bridge lease unavailable or revoked","heartbeat_ownership")
                    break
                if self.log.failed:
                    self.end(self.log.failed,"heartbeat_log")
                    break
                date=audit.stamp(s)
                w=s.get("world") or {}
                signature=(date,s.get("time"),s.get("location"),s.get("menu"),s.get("money"),round(s.get("energy",0),1),
                           s.get("health"),json.dumps(s.get("inventory"),sort_keys=True),json.dumps(w.get("quests"),
                               sort_keys=True),json.dumps({k:v for k,v in (s.get("autoMenu") or {}).items() if k not in ("typing","transitioning")},
                               sort_keys=True))
                if last_day and date!=last_day:
                    self.log.emit("day_end",previous,{"next_day":date},full=True)
                    self.log.emit("day_start",s,{"previous_day":last_day},full=True)
                if signature!=last_sample or time.monotonic()-last_at>(10 if release.enabled(s) else 2):
                    self.log.emit("snapshot",s,full=True)
                    last_sample=signature
                    last_at=time.monotonic()
                last_day=date
                previous=s
                # Never renew on a stale/focused-out frame or after cancellation.
                if self.stop.is_set():break
                if self.guard:self.guard(s)
                if not self.driver.foreground():
                    self.stop.wait(.08)
                    continue
                try:
                    ac.atomic(ac.LEASE,{"run":self.run,"session":self.session,"expiresAt":agent.unix_ms()+6000})
                    self.renew_error=None
                    renew_failed_since=None
                except OSError as exc:
                    # The bridge may briefly have a Windows file handle open.
                    # No new authorization assumed; existing lease still expires normally.
                    self.renew_error=f"{type(exc).__name__}: {exc}"
                    renew_failed_since=renew_failed_since or time.monotonic()
                    if time.monotonic()-renew_failed_since>=2:
                        self.end("Observer lease write failed: "+self.renew_error,"heartbeat_write")
                        break
                if active and not self.ack.is_set():
                    self.log.emit("bridge_ack",s,{"lease":self.run,"focus":ac.focus_detail(self.driver)},full=False)
                    self.ack.set()
                self.stop.wait(.22)
        except Exception as e:
            self.end("Observer heartbeat failed: "+type(e).__name__+": "+str(e),"heartbeat_exception")
        finally:
            try:ac.LEASE.unlink(missing_ok=True)
            except OSError:pass
    def start(self):
        self.thread=threading.Thread(target=self.heartbeat,daemon=True)
        self.thread.start()
        deadline=time.monotonic()+9
        while not self.ack.is_set() and not self.stop.is_set() and time.monotonic()<deadline:
            self.ack.wait(.10)
        if not self.ack.is_set() or self.stop.is_set():raise NavigationStop(self.reason or "No observer bridge acknowledgement")
    def close(self):
        self.end("Observer closed")
        inference.preempt_background(3)
        if self.thread:self.thread.join(timeout=4)
        for p in (ac.LEASE,ac.MENU,life.REQUEST,journey.REQUEST,ESTATE_REQUEST,gameplay_routines.TALK):
            try:p.unlink(missing_ok=True)
            except OSError:pass
    def state(self,require_ready=False,*,passive=False):
        # Passive model polling can wait briefly for Windows focus to stabilize.
        # Action controllers never wait out a focus failure with a held key.
        until=time.monotonic()+(12.0 if passive and self.sleep_transition.pending else 2.4 if passive else 0)
        while True:
            s=agent.read_state()
            state_until=time.monotonic()+.7
            while s is None and time.monotonic()<state_until and not self.stop.is_set() and self.driver.foreground():
                time.sleep(.06)
                s=agent.read_state()
            if s is None and passive and self.sleep_transition.pending and time.monotonic()<until and not self.stop.is_set() and self.driver.foreground():
                if self.guard:self.guard()
                time.sleep(.12)
                continue
            try:
                s=ac.current(s,self.driver)
            except ac.FocusInterrupted:
                if passive and not self.stop.is_set() and time.monotonic()<until:
                    time.sleep(.06)
                    continue
                raise
            if require_ready and not s.get("ready"):raise NavigationStop("Game not ready")
            return s

