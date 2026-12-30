"""One user-selected session, renewable lease, no per-task approvals."""
from __future__ import annotations
import json, os, time
import agent
from navigation import NavigationStop, ObservationInterrupted
LEASE=agent.DATA_DIR/"autonomy.json"
MENU=agent.DATA_DIR/"autonomy_menu.json"
ACTIVE=None

def atomic(path,payload):
    agent.write_request(path,payload)

class FocusInterrupted(ObservationInterrupted):
    """A real foreground check failed; no new game input may be sent."""

def focus_detail(driver):
    detail=getattr(driver,"focus_detail",None)
    info=detail() if callable(detail) else {}
    return info if isinstance(info,dict) else {}

def current(s,driver):
    a=ACTIVE
    if a is None:return None
    guard=getattr(a,"guard",None)
    if guard:
        try:guard(s)
        except RuntimeError as exc:raise NavigationStop(str(exc)) from exc
    if a.stop.is_set():
        raise ObservationInterrupted("Observer stopped: "+str(a.reason or "stop requested"))
    if not driver.foreground():
        detail=focus_detail(driver)
        raise FocusInterrupted("Game not foreground: "+str(detail.get("reason","foreground verification failed")))
    if not s:raise ObservationInterrupted("Observer state stale or unavailable")
    if s.get("session")!=a.session:raise ObservationInterrupted("Observer bridge session changed")
    if s.get("autonomyRun")!=a.run or s.get("autonomyStoppedRun")==a.run:
        raise ObservationInterrupted("Observer lease revoked or stale")
    return s
