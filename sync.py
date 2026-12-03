import argparse
import json
import os
import sys

import core


def _print_stage(title, result, limit):
    print("\n=== %s ===" % title)
    if result.get("skipped_stage"):
        print("status    : SKIPPED (%s)" % result.get("reason", ""))
        return
    print("mode      : %s (source=%s)" % ("DRY-RUN" if result["dry_run"] else "LIVE", result.get("source_mode", "bitable")))
    print("scanned   : %d items (blank title skipped: %d)" %
          (result["scanned"], result.get("blank_skipped", 0)))
    counts = result["counts"]
    if "delete" in counts:
        print("plan      : create=%(create)d update=%(update)d delete=%(delete)d skip=%(skip)d" % counts)
    else:
        print("plan      : create=%(create)d update=%(update)d skip=%(skip)d" % counts)
    if limit > 0:
        print("limit     : only first %d items will be executed" % limit)
    if result.get("blockers"):
        print("blockers  : " + ", ".join(result["blockers"]))
    for item in result["plan"][:limit or None]:
        if item["action"] != "skip":
            print("  [%s] %s" % (item["action"].upper(), item["title"]))
    if result.get("errors"):
        for e in result["errors"]:
            key = e.get("record_id") or e.get("guid") or "unknown"
            print("  ERROR %s: %s" % (key, e["error"]), file=sys.stderr)
    print("executed  : %d" % len(result["executed"]))


def main():
    ap = argparse.ArgumentParser(description="feishu tasks -> feishu base -> dida365 one-way sync")
    ap.add_argument("--run", action="store_true", help="actually write to feishu bitable / dida365")
    ap.add_argument("--json", action="store_true", help="print raw json")
    ap.add_argument("--limit", type=int, default=0, help="only execute first N planned items (LIVE trial)")
    ap.add_argument("--tasks-only", action="store_true", help="only run stage 1: feishu tasks -> bitable")
    ap.add_argument("--dida-only", action="store_true", help="only run stage 2: bitable -> dida365")
    ap.add_argument("--source", choices=["auto", "api", "cli"], default="auto",
                    help="stage 1 feishu task source (default: auto)")
    notify_group = ap.add_mutually_exclusive_group()
    notify_group.add_argument("--notify", action="store_true", help="notify Feishu on changes when both stages succeed")
    notify_group.add_argument("--notify-always", action="store_true", help="notify Feishu after a clean sync even when nothing changed")
    args = ap.parse_args()

    out = {}
    if not args.dida_only:
        out["tasks_to_bitable"] = core.sync_feishu_tasks_to_bitable(
            run=args.run, limit=args.limit, source=args.source
        )
    if not args.tasks_only:
        out["bitable_to_dida"] = core.sync_once(run=args.run, limit=args.limit)
    if args.notify or args.notify_always:
        out["notification"] = core.notify_feishu_success(
            out, run_url=os.getenv("GITHUB_RUN_URL", ""), force=args.notify_always
        )

    if args.json:
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 0
    if "tasks_to_bitable" in out:
        _print_stage("Stage 1: Feishu Tasks -> Bitable", out["tasks_to_bitable"], args.limit)
    if "bitable_to_dida" in out:
        _print_stage("Stage 2: Bitable -> Dida365", out["bitable_to_dida"], args.limit)
    if "notification" in out:
        print("notification:", json.dumps(out["notification"], ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
