#!/usr/bin/env python3
"""Release gate for application invariants, plus non-gating actual Qwen4 scores.

The strict historical entrypoints are unchanged in default mode. Every
quality assertion is recorded, not silently skipped or retried; hard
application errors, failed inference transport, permissions and source
integrity still fail the gate. Reports contain synthetic test metadata only.
"""
import argparse
import json
from pathlib import Path
import sys
import time
from live_evaluation import collect, run_case

STAGES=("progress","coverage","consecutive-1","consecutive-2","new","regression")


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage",choices=STAGES,required=True)
    parser.add_argument("--report",type=Path,required=True)
    parser.add_argument("--search-url",required=True)
    parser.add_argument("--embed-port",type=int,default=18181)
    parser.add_argument("--browser-executable",required=True)
    args=parser.parse_args()
    root=Path(__file__).resolve().parents[1]
    report={"schema":"crew-live-evaluation-v1","revision":json.loads((root/"release.json").read_text())["revision"],
            "stage":args.stage,"application":"failed","cases":[],"model_checks":[],"real_runs":[]}
    started=time.monotonic()
    try:
        with collect(report):
            if args.stage=="progress":
                from live_v0187_adaptive_acceptance import main as progress
                run_case("dynamic native traversal",progress)
            elif args.stage=="coverage":
                from live_v0188_coverage_acceptance import main as coverage
                coverage()
            else:
                from live_v0188_acceptance import main as regression
                original=sys.argv
                try:
                    sys.argv=[original[0],"--stage",args.stage,"--search-url",args.search_url,
                        "--embed-port",str(args.embed_port),"--browser-executable",args.browser_executable]
                    regression()
                finally:
                    sys.argv=original
        report["application"]="passed"
    finally:
        report["elapsed_seconds"]=round(time.monotonic()-started,2)
        checks=report["model_checks"]
        report["model_summary"]={"passed":sum(row["passed"] for row in checks),
                                 "missed":sum(not row["passed"] for row in checks),"total":len(checks)}
        with args.report.open("x") as file:
            json.dump(report,file,sort_keys=True,indent=2)
            file.write("\n")
        print("SPLIT_APPLICATION_RESULT",json.dumps({"stage":report["stage"],"application":report["application"],
              "model_summary":report["model_summary"],"model_misses":[row for row in checks if not row["passed"]],
              "real_runs":len(report["real_runs"])}),flush=True)


if __name__=="__main__":
    main()
