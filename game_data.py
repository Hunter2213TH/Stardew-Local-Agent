"""Indexed, source-separated factual data. Not an action authorizer."""
from __future__ import annotations
from contextlib import closing
from pathlib import Path
import hashlib
import json
import os
import sqlite3
import threading
import tempfile

import agent

DATA = Path(__file__).with_name("data")
WIKI = DATA / "wiki_facts.sqlite3"
_LOCK = threading.Lock()
TABLES = frozenset(("objects","crops","recipes","buildings","weapons","fish","characters","shops","machines","bigCraftables","giftTastes","fishSpawns","shopItems","bundles","activeBundles"))

def schema(db):
    db.execute("CREATE TABLE IF NOT EXISTS facts(kind TEXT,key TEXT COLLATE NOCASE, payload TEXT NOT NULL, url TEXT, PRIMARY KEY(kind,key))")
    db.execute("CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY,value TEXT NOT NULL)")
    db.execute("CREATE TABLE IF NOT EXISTS aliases(kind TEXT, name TEXT COLLATE NOCASE, key TEXT COLLATE NOCASE, PRIMARY KEY(kind,name,key))")

def build_wiki(destination=WIKI, source=None):
    """Validate and atomically replace the index; a failed build retains the old DB."""
    source = Path(source or DATA / "wiki_facts.json")
    destination = Path(destination)
    raw = source.read_bytes()
    data = json.loads(raw)
    records = data["records"]
    if data.get("schema") != 1 or not isinstance(records, list) or not records:
        raise ValueError("Empty or unsupported Wiki dataset")
    entries = []
    seen = set()
    for row in records:
        kind, key, facts, url = (row[k] for k in ("table", "key", "facts", "source_url"))
        if not isinstance(kind, str) or not isinstance(key, str) or not key.strip():
            raise ValueError("Invalid Wiki record identity")
        if not isinstance(facts, dict) or not facts or not url.startswith("https://stardewvalleywiki.com/"):
            raise ValueError("Invalid Wiki record/source")
        identity = kind, key.casefold()
        if identity in seen:
            raise ValueError(f"Duplicate Wiki record: {identity}")
        seen.add(identity)
        entries.append((kind, key, json.dumps(facts, ensure_ascii=False), url))
    destination.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=".wiki-", suffix=".building", dir=destination.parent)
    os.close(fd)
    tmp = Path(name)
    try:
        with closing(sqlite3.connect(tmp)) as db, db:
            schema(db)
            db.executemany("INSERT INTO facts VALUES(?,?,?,?)", entries)
            db.execute("INSERT INTO meta VALUES('source_sha256',?)", (hashlib.sha256(raw).hexdigest(),))
        os.replace(tmp, destination)
    finally:
        tmp.unlink(missing_ok=True)


def installed_path():
    return agent.DATA_DIR/"GameData"/"catalog.sqlite3"

def sync_installed(source=None,destination=None):
    """Atomic rebuild only if a verified catalog changed. Retain no invalid replacement."""
    src=Path(source or agent.DATA_DIR/"game_catalog_v19.json")
    dst=Path(destination or installed_path())
    if not _LOCK.acquire(blocking=False):
        return False
    tmp=None
    try:
        stat=src.stat()
        fingerprint=f"index2:{src.resolve()}:{stat.st_size}:{stat.st_mtime_ns}"
        if stat.st_size>20_000_000:
            return False
        if dst.is_file():
            with closing(sqlite3.connect(dst.resolve().as_uri()+"?mode=ro",uri=True,timeout=.1)) as c:
                if c.execute("SELECT value FROM meta WHERE key='fingerprint'").fetchone()==(fingerprint,):
                    return True
        data=json.loads(src.read_text(encoding="utf-8-sig"))
        if data.get("schema")!=1 or data.get("source")!="installed_game" or not isinstance(data.get("tables"),dict):
            return False
        dst.parent.mkdir(parents=True,exist_ok=True)
        tmp=dst.with_suffix(".building")
        if tmp.exists():
            tmp.unlink()
        with closing(sqlite3.connect(tmp)) as c,c:
            schema(c)
            total = 0
            for table, records in enrich_installed(data["tables"]).items():
                if table not in TABLES or not isinstance(records, dict):
                    continue
                for key, value in records.items():
                    if not isinstance(value, dict) or not value:
                        continue
                    c.execute("INSERT INTO facts VALUES(?,?,?,NULL)",
                              (table, key, json.dumps(value, ensure_ascii=False)))
                    total += 1
                    for alias in (value.get("Name"), value.get("name"), value.get("harvest_name"), value.get("seed_name")):
                        if isinstance(alias, str) and alias.strip():
                            c.execute("INSERT OR IGNORE INTO aliases VALUES(?,?,?)", (table, alias, key))
            if not total:
                raise ValueError("Installed-game export has no usable facts")
            c.execute("INSERT INTO meta VALUES('fingerprint',?)", (fingerprint,))
            c.execute("INSERT INTO meta VALUES('export_errors',?)", (json.dumps(data.get("errors", [])),))
        os.replace(tmp,dst)
        return True
    except (OSError,ValueError,TypeError,sqlite3.Error):
        return False
    finally:
        if tmp and tmp.exists():
            try:tmp.unlink()
            except OSError:pass
        _LOCK.release()

def rows(path,kind,key=None,limit=100):
    try:
        with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro",uri=True,timeout=.05)) as c:
            sql="SELECT key,payload,url FROM facts WHERE kind=?"
            params=[kind]
            if key is not None:
                if path != WIKI and isinstance(key, str):
                    key = key.removeprefix("(O)").removeprefix("(BC)")
                has_aliases = c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='aliases'").fetchone()
                if has_aliases:
                    sql += " AND (key=? OR key IN (SELECT key FROM aliases WHERE kind=? AND name=?))"
                    params.extend((key, kind, key))
                else:
                    sql += " AND key=?"
                    params.append(key)
            return [{"key":k,"facts":json.loads(v),"source_url":u} for k,v,u in c.execute(sql+" ORDER BY key LIMIT ?",(*params,limit))]
    except (OSError,ValueError,sqlite3.Error):
        return []

def counts(path=WIKI):
    try:
        with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro",uri=True,timeout=.05)) as c:
            return dict(c.execute("SELECT kind,COUNT(*) FROM facts GROUP BY kind"))
    except (OSError,sqlite3.Error):
        return {}

def lookup_wiki(kind,key=None):
    return rows(WIKI,kind,key,32)

def enrich_installed(tables):
    """Derive factual crop yields/prices by joining the installed schema.
    A conditional offer is an estimate, never an admitted shop purchase.
    """
    objects=tables.get("objects",{})
    shop=tables.get("shopItems",{})
    crops=tables.get("crops",{})
    if not all(isinstance(v,dict) for v in (objects,shop,crops)):
        raise ValueError("Malformed installed game data tables")
    seed_offers={}
    for row in shop.values():
        if not isinstance(row,dict):continue
        key=row.get("ItemId")
        price=row.get("Price")
        if isinstance(key,str) and type(price) is int and price>=0:
            seed_offers.setdefault(key.removeprefix("(O)"),[]).append({
                "shop":row.get("parent"),"price":price,"condition":row.get("Condition")})
    for key,row in crops.items():
        if not isinstance(row,dict):continue
        harvest=str(row.get("HarvestItemId","")).removeprefix("(O)")
        phases=row.get("DaysInPhase")
        if isinstance(phases,list) and all(type(x) is int and x>=0 for x in phases):
            row["growth_days"]=sum(phases)
        harvest_row=objects.get(harvest)
        row["base_sell"]=harvest_row.get("Price") if isinstance(harvest_row,dict) else None
        row["seed_offers"]=seed_offers.get(key.removeprefix("(O)"),[])
        seed_row = objects.get(key.removeprefix("(O)"))
        if isinstance(seed_row, dict):
            row["seed_name"] = seed_row.get("Name")
        if isinstance(harvest_row, dict):
            row["harvest_name"] = harvest_row.get("Name")
    fish = tables.get("fish", {})
    recipes = tables.get("recipes", {})
    if not isinstance(fish, dict) or not isinstance(recipes, dict):
        raise ValueError("Malformed fish or recipe table")
    for key, row in fish.items():
        if not isinstance(row, dict):
            continue
        item = objects.get(key.removeprefix("(O)"), {})
        if isinstance(item, dict):
            row["base_sell"] = item.get("Price")
    for row in recipes.values():
        if not isinstance(row, dict) or not isinstance(row.get("ingredients"), str):
            continue
        tokens = row["ingredients"].split()
        if not tokens or len(tokens) % 2:
            continue
        try:
            pairs = [(tokens[i], int(tokens[i + 1])) for i in range(0, len(tokens), 2)]
        except ValueError:
            continue
        if any(qty <= 0 for _, qty in pairs):
            continue
        row["ingredient_items"] = []
        for item_id, qty in pairs:
            obj = objects.get(item_id.removeprefix("(O)"), {})
            row["ingredient_items"].append({"id": item_id, "quantity": qty,
                "name": obj.get("Name") if isinstance(obj, dict) else None})
    return tables


def catalog_health(path=None):
    """Missing/failed tables are visible; row counts are not a completeness claim."""
    path = Path(path or installed_path())
    totals = counts(path)
    errors = []
    try:
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=.05)) as db:
            row = db.execute("SELECT value FROM meta WHERE key='export_errors'").fetchone()
            errors = json.loads(row[0]) if row else []
    except (OSError, ValueError, sqlite3.Error):
        pass
    return {"rows": sum(totals.values()), "tables": totals,
            "missing_or_empty": sorted(TABLES - totals.keys()), "export_errors": errors,
            "path": str(path)}


def fish_candidates(s, season):
    """Advisory matches at the current location/time; unknown conditions fail closed."""
    now = s.get("time")
    if type(now) is not int:
        return []
    weather = (s.get("daily") or {}).get("weather") or {}
    if type(weather.get("rain")) is not bool:
        return []
    rain = weather["rain"] or weather.get("storm") is True
    location = s.get("location")
    locations = {"Beach": {"Ocean"}, "Town": {"Town River"},
                 "Forest": {"Forest River", "Forest Pond", "Forest Waterfalls"},
                 "Mountain": {"Mountain Lake"}, "Woods": {"Secret Woods"},
                 "Sewer": {"Sewers"}, "Desert": {"Desert"},
                 "WitchSwamp": {"Witch's Swamp"}, "BugLand": {"Mutant Bug Lair"}}
    waters = locations.get(location, set())
    result = []
    for row in rows(WIKI, "fish", limit=200):
        f = row["facts"]
        if f.get("kind") != "normal" or not waters.intersection(f.get("locations", [])):
            continue
        if season not in f.get("seasons", []):
            continue
        if f.get("min_fishing_level") is not None:
            # No independently observed fishing level at this boundary.
            continue
        ranges = f.get("time_ranges") or ([f["time_range"]] if f.get("time_range") else [])
        if ranges and not any(a <= now < b for a,b in ranges):
            continue
        condition = f.get("weather")
        if condition == "rain" and not rain or condition in ("sun", "sun_or_wind") and (rain or weather.get("snow")):
            continue
        if condition not in ("any", "rain", "sun", "sun_or_wind"):
            continue
        result.append({"name": row["key"], "base_sell": f.get("base_sell"),
                       "difficulty": f.get("difficulty"), "locations": sorted(waters.intersection(f["locations"])),
                       "time_ranges": ranges, "weather": condition})
    # Easy fish first, then price: advisory, not a promise that the tile can spawn a fish.
    return sorted(result, key=lambda f: (f["difficulty"] or 999, -(f["base_sell"] or 0), f["name"]))[:5]


def relevant_recipes(options, installed):
    names = []
    for opt in options or ():
        data = getattr(opt, "data", None) or {}
        name = data.get("recipe")
        if isinstance(name, str) and name not in names:
            names.append(name)
    output = []
    for name in names[:6]:
        local = rows(installed, "recipes", name, 1)
        wiki = lookup_wiki("recipes", name)
        if local or wiki:
            output.append({"name": name, "source": "installed_game" if local else "wiki_advisory",
                           "facts": (local or wiki)[0]["facts"], "requires_live_unlock": True})
    return output


def context(s,options=()):
    """Small seasonal, numeric context; no assumed recipe unlocks/prices or action grants."""
    season=str(s.get("season","")).lower()
    day=s.get("day")
    if type(day) is not int or not 1<=day<=28:
        return {}
    remaining=28-day
    crops=[r for r in rows(WIKI,"crops") if season in r["facts"]["seasons"] and r["facts"]["growth_days"]<=remaining]
    def economic_estimate(row):
        f=row["facts"]
        price,sell,yield_min=f.get("seed_price"),f.get("base_sell"),f.get("min_yield")
        if any(type(x) is not int or x<0 for x in (price,sell,yield_min)):
            return None
        regrow=f.get("regrow_days",0)
        harvests=1+(remaining-f["growth_days"])//regrow if type(regrow) is int and regrow>0 else 1
        return {"harvests":harvests,"gross_min_base":harvests*sell*yield_min,
                "net_before_other_costs":harvests*sell*yield_min-price}
    crops.sort(key=lambda r:(r["facts"]["purchase_condition"] is not None,
        economic_estimate(r) is None,-(economic_estimate(r) or {}).get("net_before_other_costs",0),
        r["facts"]["growth_days"],r["key"]))
    calendar=[r for table in ("characters","festivals") for r in rows(WIKI,
        table) if (r["facts"].get("birthday_season") or r["facts"].get("season"))==season and day in (r["facts"].get("days") or [r["facts"].get("birthday_day")])]
    installed=installed_path()
    available=counts(installed)
    owned=[]
    wiki_owned = []
    for item in list(s.get("inventory") or [])[:36]:
        if not isinstance(item,dict):continue
        key=item.get("id")
        if not isinstance(key,str):continue
        key=key.removeprefix("(O)")
        found=rows(installed,"objects",key,1) if available else []
        seed=rows(installed,"crops",key,1) if available else []
        if found or seed:
            owned.append({"id":key,"count":item.get("count"),"object":found[0]["facts"] if found else None,"seed":seed[0]["facts"] if seed else None})
        elif len(wiki_owned) < 8 and isinstance(item.get("name"), str):
            wiki = lookup_wiki("objects", item["name"])
            if wiki:
                wiki_owned.append({"id": key, "name": item["name"], "facts": wiki[0]["facts"]})
        if len(owned) >= 8:
            break
    families={getattr(o,"family","") for o in options or ()}
    extra={}
    reserve=s.get("bundleReserve") or {}
    if reserve:
        extra["bundle_reserve"]={"source":reserve.get("source"),"complete":reserve.get("complete"),
                                  "missing_items":reserve.get("items",[])[:16]}
    if families&{"social","quests"}:
        names=[n.get("id") for n in ((s.get("world") or {}).get("npcs") or []) if isinstance(n,dict)]
        extra["nearby_gift_rules"]=[r for name in names[:4] if isinstance(name,str)
                                   for r in (rows(installed,"giftTastes",name,1) or lookup_wiki("giftTastes",name))]
    if families&{"development","clearing","storage"}:
        extra["upgrade_tiers"]=[{"tier":r["key"],**r["facts"]} for r in rows(WIKI,"tools") if r["key"]!="Upgrade"]
    if "fishing" in families:
        extra["season_fish"] = fish_candidates(s, season)
    recipes = relevant_recipes(options, installed)
    if recipes:
        extra["candidate_recipes"] = recipes
    return {"source":"Wiki advisory; installed data and live state win",
            "days_left":remaining,"seasonal_crops":[{"name":r["key"],**r["facts"],"season_estimate":economic_estimate(r)} for r in crops[:6]],
            "today_calendar":[{"name":r["key"],**r["facts"]} for r in calendar[:6]],
            "installed_counts":available,"installed_owned":owned,"wiki_owned_advisory":wiki_owned,**extra}

if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="Structured knowledge index")
    parser.add_argument("--inspect", action="store_true", help="Show source coverage without changing data")
    args = parser.parse_args()
    if not args.inspect:
        build_wiki()
    print(json.dumps({"wiki": counts(), "installed_game": catalog_health()}, indent=2, ensure_ascii=False))
