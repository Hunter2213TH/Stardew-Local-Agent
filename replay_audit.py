"""Read-only compact log diagnosis. No game, model, network, or memory writes.
Use: python replay_audit.py [path to *_events.txt]
"""
from collections import Counter
from pathlib import Path
import argparse,json,re
import logpaths,audit

HEADER=re.compile(r"^\[(\d\d:\d\d).*?\] #(\d+) (\w+)")
def analyze(path):
    stats=Counter()
    last=[]
    loops=[]
    review=[]
    issues=[]
    crafted=Counter()
    deposits=Counter()
    event=""
    seq=0
    clock=""
    versions=set()
    walk_reasons=Counter()
    bed_errors=Counter()
    prediction=Counter()
    with Path(path).open(encoding="utf-8-sig",errors="replace") as f:
        for line in f:
            if line.startswith("REPLAY "):stats["replay_cases"]+=1
            if line.startswith("["):
                versions.update(re.findall(r"AI_VERSION=([^ |\n]+)",line))
                m=HEADER.match(line)
                clock,seq,event=m.groups() if m else ("",0,"")
            elif line.startswith("DETAIL ") and event:
                try:d=json.loads(line[7:])
                except (ValueError,TypeError):continue
                if not isinstance(d,dict):continue
                if event in ("watchdog_issue","activity_watchdog"):
                    issues.append({"time":clock,"seq":seq,"reason":d.get("issue") or d.get("reason"),"target":d.get("objective")})
                elif event=="cognitive_review":
                    review.append({"time":clock,"seq":seq,"class":d.get("review_class","legacy"),"source":d.get("source"),"error":d.get("error")})
                elif event=="native_walk_result":
                    phase=d.get("phase","unknown")
                    stats["native_walk:"+phase]+=1
                    if phase in ("rejected","interrupted","blocked"):
                        walk_reasons[str(d.get("code") or d.get("reason") or "unknown")]+=1
                elif event=="phase_error" and "bed entry pair" in str(d.get("error","")).lower():
                    bed_errors["exhausted_pairs"]+=1
                elif event=="bed_recovery_hold":stats["bed_recovery_hold"]+=1
                elif event=="menu_progress":stats["menu:"+str(d.get("changed","blocked"))]+=1
                elif event=="predictive_plan" and "proposed" in d:
                    prediction["proposed"]+=len(d.get("proposed") or [])
                    prediction["validated"]+=len(d.get("validated") or [])
                elif event=="night_complete":stats["verified_save"]+=1
                elif event=="loot_collected":stats["verified_loot"]+=1
                elif event=="shipping_pending":stats["verified_shipping"]+=1
                elif event=="quest_board_result":stats["quest_board_result"]+=1
                elif event=="letter_observed":stats["letter_pages"]+=1
                elif event=="phase_after":
                    choice=d.get("choice") or {}
                    if not isinstance(choice,dict):continue
                    k=choice.get("kind","")
                    o=d.get("outcome","")
                    data=choice.get("data") or {}
                    stats["phase:"+str(k)+":"+str(o)]+=1
                    if data.get("action") in ("craft_path","craft_useful") and o=="confirmed":crafted[data.get("output")]+=1
                    if data.get("action")=="deposit" and o=="confirmed":deposits[data.get("id")]+=1
                    if k=="explore" and o=="confirmed" and choice.get("objective","").startswith("sector:") and data.get("tile"):
                        q=tuple(data["tile"])
                        last.append((choice.get("objective"),q))
                        last=last[-6:]
                        if len(last)>=4 and last[-1]==last[-3] and last[-2]==last[-4] and last[-1]!=last[-2]:
                            loops.append({"time":clock,"seq":seq,"objective":last[-1][0],"waypoints":[last[-2][1],last[-1][1]]})
                    elif k not in ("wait","explore","approach"):last=[]
    return {"file":Path(path).name,"writer_versions":sorted(versions),"counts":dict(stats),"reviews":review,"watchdog_events":issues[-70:],
            "repeated_waypoint_patterns":loops[:40],"crafted_and_deposited_same_item":{k:{"crafted_batches":v,"deposited_stacks":deposits[k]} for k,v in crafted.items() if deposits[k]},
            "native_walk_reasons":dict(walk_reasons),"bed_errors":dict(bed_errors),"predictive":dict(prediction),
            "notice":"Observed records only; pattern matches are diagnostic hints, not full game simulation."}
def main(argv=None):
    p=argparse.ArgumentParser()
    p.add_argument("path",nargs="?")
    p.add_argument("--table",action="store_true",help="Human-readable daily KPI and wait reasons")
    args=p.parse_args(argv)
    if args.path:path=Path(args.path)
    else:
        files=list(audit.log_files(logpaths.research_root()))
        if not files:
            print("No research event logs.")
            return 0
        path=max(files,key=lambda x:x.stat().st_mtime)
    if args.table:
        import daily_metrics,daily_tables
        writers=daily_metrics.collect(path)
        if writers:
            print("Daily log:",path)
            for writer in sorted(writers):
                summary=daily_metrics.report(path,writer)
                print(daily_tables.summary(summary,saved=bool(summary["counts"].get("saved_days"))))
            return 0
    report=analyze(path)
    print(json.dumps(report,ensure_ascii=False,indent=2))
    return 0
if __name__=="__main__":raise SystemExit(main())
