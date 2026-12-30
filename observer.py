"""Stable public facade for the decomposed observer. Import subsystems directly for new code."""
from __future__ import annotations
import argparse, json, time, uuid, threading, urllib.request
from collections import Counter
from dataclasses import dataclass, asdict
from pathlib import Path
import homestead, knowledge, daily, atlas, gameplay_routines, brain, reflex, inference, executive
import mission_runtime as mr
import mission_engine,task_director,crafting_policy,release,npc_commitment
import agent, audit, autonomy_context as ac, career, design, life, longrun as lr, manager as m, journey, worldtravel, agency
from navigation import Grid, NavigationStop, ObservationInterrupted, observation_interrupted, tile_of, manhattan, astar, wait_for_arm
from farming import FarmDriver, plots_from, adjacent_path, eligible
from memory import Memory, save_key

from observer_types import Option
from observer_options import options, shortlist
from observer_planning import MODEL_LOCK, request_model, priority_model, decision, routine_answer, choose_activity
from observer_estate import ESTATE_REQUEST, estate_execute
from observer_lease import Lease
from observer_menu import (MENU_PROGRESS, NPC_QUESTIONS, NPC_METHODS, UNSUPPORTED_MENUS, SHIPPING_SENT,
    menu_fingerprint, menu_progress, native_menu, resumable_state, seed_total, held_item,
    shop_total, store_held, shop_options, question_identity, nonspending_npc_question,
    npc_answer_ready, answer_npc_question, menu_cycle)
from observer_actions import execute
from observer_runtime import Recovery, experiment, main

if __name__ == "__main__":
    raise SystemExit(main())
