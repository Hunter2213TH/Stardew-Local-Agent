"""Observer subsystem: types. """
from __future__ import annotations
from dataclasses import dataclass


@dataclass
class Option:
    id:str
    kind:str
    why:str
    data:dict
    score:int=0
    family:str=""
    objective:str=""

