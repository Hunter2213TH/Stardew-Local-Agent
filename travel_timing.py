"""Evidence-based return ETA. Only confirmed same-day crossings produce samples."""
from __future__ import annotations

import math


def sample(before, after):
    import knowledge
    if (before.get("saveKey") != after.get("saveKey")
            or before.get("session") != after.get("session")
            or knowledge.date_number(before) != knowledge.date_number(after)
            or before.get("location") == after.get("location")):
        return None
    elapsed=knowledge.minutes(after["time"])-knowledge.minutes(before["time"])
    if not 0<=elapsed<=180:
        return None
    result={"game_minutes":elapsed}
    a,b=before.get("publishedAt"),after.get("publishedAt")
    if type(a) is int and type(b) is int and 0<b-a<=420000:
        result["wall_ms"]=b-a
    return result


def remember(profile,before,after):
    obs=sample(before,after)
    if obs is None:
        return None
    edge=before["location"]+">"+after["location"]
    rows=profile.data.setdefault("travel_timing",{})
    previous=rows.setdefault(edge,[])
    previous.append(obs)
    del previous[:-12]
    while len(rows)>256:
        rows.pop(next(iter(rows)))
    profile.dirty=True
    return obs


def observed_minutes(profile,source,destination):
    if profile is None or not isinstance(getattr(profile,"data",None),dict):
        return None
    edge=source+">"+destination
    rows=profile.data.get("travel_timing",{}).get(edge,[])
    values=[x.get("game_minutes") for x in rows if isinstance(x,dict)]
    values=[max(10,x) for x in values if type(x) is int and 0<=x<=180]
    if not values:
        values=[max(10,x) for x in profile.data.get("travel",{}).get(edge,[]) if type(x) is int and 0<=x<=180]
    if not values:
        return None
    # Nearest-rank 80th percentile, not the optimistic arithmetic mean.
    values.sort()
    return values[max(0,math.ceil(.8*len(values))-1)]


def home_eta(route,router,profile=None):
    geometric=router.eta(route)
    if not route or profile is None or not isinstance(getattr(profile,"data",None),dict):
        return geometric
    estimates=[]
    for a,b in zip(route,route[1:]):
        measured=observed_minutes(profile,a,b)
        if measured is None:
            # Unknown future segments use the existing geometry and travel
            # estimate; never assume that zero observed minutes means zero time.
            measured=router.cost(a,None,b)
        estimates.append(measured)
    return math.ceil(max(geometric,sum(estimates)))
