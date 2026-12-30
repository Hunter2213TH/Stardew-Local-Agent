"""Single guarded native toolbar selection; no blind key retries."""
import time
import uuid

import agent
import audit
import autonomy_context as ac
from navigation import NavigationStop

REQUEST = agent.DATA_DIR / "estate_action.json"


def select(ctl, state, item):
    lease = ac.ACTIVE
    slot = item["slot"]
    if lease is None:
        raise NavigationStop("Native toolbar selection needs a live lease")
    import life
    fresh = lease.state(require_ready=True)
    bar = fresh.get("toolbar", [])
    actual = bar[slot] if 0 <= slot < min(12, len(bar)) else None
    if (not actual or actual.get("id") != item.get("id") or
            fresh.get("location") != state.get("location") or
            life.date_key(fresh)!=life.date_key(state)):
        raise NavigationStop("Toolbar item changed before selection")
    ident = uuid.uuid4().hex
    payload = dict(id=ident, run=lease.run, session=lease.session,
                   source=fresh["location"], date=life.date_key(fresh),
                   action="select_slot", slot=slot, itemId=actual["id"],
                   count=actual["count"], expiresAt=agent.unix_ms()+1800)
    audit.emit("toolbar_select_before", fresh, payload, action="select_slot")
    try:
        ac.atomic(REQUEST, payload)
        until = time.monotonic()+3
        while time.monotonic() < until:
            after = lease.state(require_ready=True)
            ack = after.get("estateStatus") or {}
            if ack.get("id") == ident:
                if ack.get("phase") == "rejected":
                    raise NavigationStop("Native toolbar selection rejected: "+str(ack.get("reason")))
                bar = after.get("toolbar", [])
                current = bar[slot] if slot < len(bar) else None
                if (ack.get("phase") == "authorized" and after.get("selectedSlot") == slot
                        and current and current.get("id") == actual["id"]
                        and current.get("count") == actual["count"]):
                    audit.emit("toolbar_select_after", after, ack, action="select_slot", outcome="confirmed")
                    return
            time.sleep(.06)
        raise NavigationStop("Native toolbar selection unconfirmed; no tool input")
    finally:
        try:
            REQUEST.unlink(missing_ok=True)
        except OSError:
            pass
