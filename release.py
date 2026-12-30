"""Release identity written by the agent itself, not inferred from SMAPI."""
VERSION = "2.7.0"
BRIDGE_VERSION = "2.6.0"
WRITER = VERSION + "-beta"
def enabled(s):
    return s.get("taskV21Version") == 1
