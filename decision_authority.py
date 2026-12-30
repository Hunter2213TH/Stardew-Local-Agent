"""Single goal owner for v2.x. Other layers report evidence or veto unsafe actions.

The selected Option is immutable in intent; location/geometry is refreshed by
observer_runtime.refresh_goal. Background LLM proposals never dispatch input.
"""
import task_director
import cognitive
import strategy
import release

def owner(s):
    return task_director if release.enabled(s) else cognitive if cognitive.enabled(s) else strategy

def current_goal(s,profile):
    if not release.enabled(s):return None
    active=task_director.state(s,profile).get("active") or {}
    return {"owner":"task_director","id":active.get("id"),"status":active.get("status"),
            "family":active.get("family")}

def commit(s,profile,choice):
    """Commit one already validated goal before legacy evidence mirrors."""
    if release.enabled(s):
        task_director.begin(s,profile,choice)
