"""Original, local strategy hints; not game assets, borrowed player recordings,
or model training. Live state always overrides these suggestions."""
GENERAL=(
    "A productive day advances a concrete goal; finish a local chore batch before unrelated travel.",
    "Distinguish planting from harvesting: plan harvest only for a crop observed ready, and buy seed only when seasonal growth fits.",
    "Reserve materials and money for actual quests and plans; evaluate a purchase against the observed balance, stock and alternatives.",
    "Use the appropriate owned tool on genuinely observed farm debris; preserve planted crops and designated paths.",
    "If a route fails, learn the actual failed approach, choose a distinct verified route or defer that goal. Never walk for its own sake.",
    "Plan a route home with time to spare using the actual travel history; sleep and verify the game saved rather than merely standing beside the bed.",
    "Use remaining time for useful low-energy local opportunities such as observed conversations, quests or collection; never assume waiting restores energy.",
)
SOCIAL=(
    "Respond to the NPC's actual question, not a guessed answer. Choose from the live offered options.",
    "Be consistent with the agent's own goals and prior interactions. Different personalities and relationships are valid.",
    "A menu change is evidence of response submission, not proof of affection or quest completion; use later observed results.",
)
def context(scope,s=None,opts=None):
    base=list(SOCIAL) if scope in ("dialogue","dialogue_or_project","relationship") else list(GENERAL) if scope in ("daily_plan",
        "recovery_plan","activity","tactical_plan","farm_development","shop_budget") else []
    if s is not None and s.get("modularVersion"):
        try:
            import learning
            base+=learning.retrieve_cards(scope,s,opts)
        except (OSError,ValueError,RuntimeError):pass
    return base
