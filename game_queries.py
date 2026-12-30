"""Typed observation queries for the local executive. No actions or network.
Static facts are explicitly separated from verified live state.
"""
from collections import Counter
from copy import deepcopy
import game_data
import life, world_model

TABLES=frozenset(("objects","crops","recipes","buildings","weapons","fish","characters","shops","machines","bigCraftables","giftTastes","fishSpawns","shopItems","bundles","activeBundles"))
WIKI_ONLY=frozenset(("festivals","tools","mines","processing"))
LIVE=frozenset(("quests","npc","inventory","weather","shop","machines","buildings","relationships"))

def queries(s,kind,key=None,*,catalog=None):
    if kind not in TABLES|LIVE|WIKI_ONLY:raise ValueError("Unknown query kind")
    if key is not None and (not isinstance(key,str) or len(key)>120):raise ValueError("Invalid query key")
    w=s.get("world") or {}
    d=s.get("daily") or {}
    # Explicitly distinguish static 'catalog' and live 'observed'.
    mapping={"quests":w.get("quests"),"npc":w.get("npcs"),"inventory":s.get("inventory"),
             "weather":d.get("weather"),"shop":d.get("shops"),"machines":d.get("machines"),
             "buildings":w.get("buildings"),"relationships":w.get("relationships")}
    def lookup(rows):
        if isinstance(rows,list):
            return [deepcopy(r) for r in rows if isinstance(r,dict) and (key is None or key in (str(r.get("id")),str(r.get("type")),str(r.get("name"))))][:64]
        if isinstance(rows,dict):return deepcopy(rows.get(key) if key is not None else rows)
        return None
    tables=(world_model.catalog() if catalog is None else catalog).get("tables",{})
    records=tables.get(kind,{})
    candidates=(key,key[3:] if key and key.startswith("(O)") else key,key[4:] if key and key.startswith("(BC)") else key)
    static=next((deepcopy(records[k]) for k in candidates if k in records),None) if key is not None and isinstance(records,dict) else None
    return {"query":kind,"key":key,"observed":lookup(mapping.get(kind)),
            "wiki_advisory":game_data.lookup_wiki(kind,key),"installed_index":game_data.rows(game_data.installed_path(),
                kind,key,16),"catalog":static,"catalog_count":len(records) if isinstance(records,dict) else 0,
            "observation":{"session":s.get("session"),"revision":s.get("snapshotRevision"),"location":s.get("location"),"date":[s.get("year"),s.get("season"),s.get("day")],"time":s.get("time")},
            "note":"Catalog is advisory, not proof of unlock or a live price. Null means not observed."}

def compact(s,p):
    import cognitive
    w=s.get("world") or {}
    d=s.get("daily") or {}
    cat=world_model.catalog().get("tables",{})
    inv=s.get("inventory") or []
    owned=[]
    for i in inv:
        if not isinstance(i,dict) or not isinstance(i.get("id"),str):continue
        q=i["id"]
        row=cat.get("objects",{}).get(q.removeprefix("(O)"),{})
        owned.append({"id":q,"count":i.get("count"),"kind":i.get("kind"),"price":row.get("Price"),"category":row.get("Category")})
    quest_rows=[]
    for q in life.rows(w,"quests"):
        quest_rows.append({k:q.get(k) for k in ("id","completed","kind","target","item","count","daysLeft")})
    return {"known_inventory":owned[:36],"quests":quest_rows[:20],
            "active_quests":[q["id"] for q in quest_rows if q["completed"] is False],
            "weather":d.get("weather"),"shops_open":d.get("shops"),
            "machines":(d.get("machines") or [])[:12],"free_slots":cognitive.free_slots(s),
            "catalog_counts":{k:len(v) for k,v in cat.items() if isinstance(v,dict)}}
