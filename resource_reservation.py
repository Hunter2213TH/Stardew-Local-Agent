"""Reserve project materials based on actual learned recipe and remaining targets.
A whole-stack deposit must not remove a committed quantity. No inventory writes."""
from collections import Counter
import life
def wanted(s,p):
    import projects
    r=projects.root(p)
    learn=projects.recipes(s)
    reserved=Counter()
    for key,row in r["goals"].items():
        if row.get("kind")!="path" or row.get("done") or not row.get("targets"):continue
        rec=learn.get(row.get("name"))
        if not rec:continue
        remain=len(set(map(tuple,row["targets"]))-set(map(tuple,row.get("placed",[]))))
        if not remain:continue
        out=rec.get("output")
        if not out:continue
        reserved[out]+=remain
        # Only one batch of ingredients need stay in the bag at once.
        if life.count_item(s,out)==0:
            for i in rec.get("ingredients",[]):reserved[i["id"]]+=i["count"]
    if s.get("taskV21Version")==1:
        for out in (p.data.get("craft_v21",{}).get("pending",{}) or {}).values():
            reserved[out]+=1
    return reserved
def may_remove(s,p,item,count=None):
    if not s.get("missionVersion") or not p:return True
    q=item.get("id")
    n=item.get("count",0) if count is None else count
    return life.count_item(s,q)-n>=min(life.count_item(s,q),wanted(s,p).get(q,0))
