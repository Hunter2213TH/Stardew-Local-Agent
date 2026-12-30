"""Two local LLM roles, one physical executor. No cloud endpoints or raw input."""
from __future__ import annotations
from dataclasses import dataclass
import os, threading, json
from pathlib import Path

BASE="qwen2.5:7b-instruct"
FAST="qwen2.5:3b-instruct"
STRONG="qwen3:8b"
PROFILES={"balanced":(BASE,FAST),"strong":(STRONG,FAST),"compact":(FAST,FAST)}
STRATEGIC_SCOPES={"cognitive_review","daily_plan","farm_development","relationship","dialogue_or_project","future_planning","recovery_plan"}
DEFAULT_CONFIG=Path(__file__).with_name("brain_config.json")
CONFIG=(Path(os.environ.get("LOCALAPPDATA",str(Path.home()))) / "StardewLocalAgent" / "Settings" / "brain_config.json"
        if os.environ.get("STARDEW_AGENT_MANAGED") == "1" else DEFAULT_CONFIG)

def settings(path=None):
    try:
        d=json.loads(Path(path or CONFIG).read_text(encoding="utf-8-sig"))
        if not isinstance(d,dict):d={}
    except (OSError,ValueError):d={}
    profile=os.environ.get("STARDEW_BRAIN_PROFILE",d.get("profile","balanced"))
    if profile not in PROFILES:profile="balanced"
    return {"profile":profile,"auto_download":d.get("auto_download",True) is True,
            "structured_logs":d.get("structured_logs",False) is True}

@dataclass(frozen=True)
class Spec:
    role:str
    model:str
    desired:str
    keep_alive:str|int
    context:int
    @property
    def fallback(self):return self.model!=self.desired
    def adapt(self,payload):
        opts=dict(payload.get("options") or {})
        opts["num_ctx"]=self.context
        # Avoid multiplying memory by parallel prompts. Qwen3 supports switching
        # off thinking so a short schema-constrained answer fits the token cap.
        d={**payload,"model":self.model,"keep_alive":self.keep_alive,"options":opts}
        if self.model==STRONG:d["think"]=False
        else:d.pop("think",None)
        return d

class Router:
    def __init__(self,profile=None):
        self.profile=profile if profile in PROFILES else settings()["profile"]
        self.lock=threading.Lock()
        self.tags=None
    def availability(self,tags):
        with self.lock:self.tags=None if tags is None else frozenset(t for t in tags if isinstance(t,str))
    def installed(self):
        with self.lock:return self.tags
    def desired(self):
        return PROFILES[self.profile]
    def missing(self):
        tags=self.installed()
        if tags is None:return []
        primary,fast=self.desired()
        # Specialist first when an existing usable strategy model is present;
        # otherwise get a strategy model before increasing the role count.
        order=(fast,primary) if primary in tags or BASE in tags else (primary,fast)
        return [m for m in order if m not in tags]
    def select(self,scope,explicit=None):
        role="strategist" if scope in STRATEGIC_SCOPES else "specialist"
        primary,fast=self.desired()
        tags=self.installed()
        desired=explicit or (primary if role=="strategist" else fast)
        if explicit:model=explicit
        elif tags is None:
            model=desired # prefer the requested role before tag discovery
        else:
            # If requested model is absent use a known installed model; if none
            # are installed, the existing deterministic fallback handles it.
            candidates=(desired,primary,BASE,fast,STRONG)
            model=next((m for m in candidates if m in tags),desired)
        primary_live=next((m for m in (primary,BASE,fast,STRONG) if tags is not None and m in tags),BASE)
        specialist_live=next((m for m in (fast,primary,BASE,STRONG) if tags is not None and m in tags),BASE)
        dual=primary_live!=specialist_live
        # A rare strategic call releases its slot afterwards. The compact
        # tactical model uses indefinite keep_alive; Ollama can evict it under memory pressure.
        # We do not start simultaneous inferences, force GPU fit or alter Ollama globally.
        keep=0 if role=="strategist" and dual else -1
        context=8192 if role=="strategist" and dual else 4096
        return Spec(role,model,desired,keep,context)
    def describe(self):
        a=self.select("daily_plan")
        b=self.select("tactical_plan")
        return {"profile":self.profile,"strategist":a.model,"specialist":b.model,
                "desired_strategist":a.desired,"desired_specialist":b.desired,
                "dual_active":a.model!=b.model,"using_fallback":a.fallback or b.fallback,
                "fast_keep_alive":b.keep_alive,"strategist_keep_alive":a.keep_alive,"installed": sorted(self.installed() or [])}

ACTIVE=Router()
def select(scope,explicit=None):return ACTIVE.select(scope,explicit)
def describe():return ACTIVE.describe()
