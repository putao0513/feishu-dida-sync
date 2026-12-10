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
    elif "archive" in counts:
        print("plan      : create=%(create)d update=%(update)d archive=%(archive)d skip=%(skip)d" % counts)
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
    ap.add_argument("--tasks-only", action="store_true", help="only run stage 1A: feishu tasks -> bitable")
    ap.add_argument("--boards-only", action="store_true", help="only run stage 1B: project boards -> bitable")
    ap.add_argument("--dida-only", action="store_true", help="only run stage 2: bitable -> dida365")
    ap.add_argument("--source", choices=["auto", "api", "cli"], default="auto",
                    help="stage 1 feishu task source (default: auto)")
    ap.add_argument("--digest", action="store_true", help="send daily work digest to Feishu DM")
    notify_group = ap.add_mutually_exclusive_group()
    notify_group.add_argument("--notify", action="store_true", help="notify Feishu on changes when both stages succeed (and alert on errors)")
    notify_group.add_argument("--notify-always", action="store_true", help="notify Feishu after a clean sync even when nothing changed (and alert on errors)")
    args = ap.parse_args()

    run_url = os.getenv("GITHUB_RUN_URL", "")
    if args.digest:
        try:
            res = core.notify_feishu_digest(dry=(not args.run))
            if args.json:
                print(json.dumps(res, ensure_ascii=False, indent=2))
            else:
                print(res["digest"]["message"])
                print("notification:", json.dumps(res["notification"], ensure_ascii=False))
            return 0
        except Exception as e:
            core.notify_feishu_failure(error_text="每日晨报生成失败: %s" % e, run_url=run_url)
            print("ERROR:", e, file=sys.stderr)
            return 1

    out = {}
    fatal_error = ""
    run_all = not (args.tasks_only or args.boards_only or args.dida_only)
    try:
        if run_all or args.tasks_only:
            out["tasks_to_bitable"] = core.sync_feishu_tasks_to_bitable(
                run=args.run, limit=args.limit, source=args.source
            )
        if run_all or args.boards_only:
            out["boards_to_bitable"] = core.sync_project_boards_to_bitable(
                run=args.run, limit=args.limit
            )
        if run_all or args.dida_only:
            out["bitable_to_dida"] = core.sync_once(run=args.run, limit=args.limit)
    except Exception as e:
        fatal_error = str(e) or type(e).__name__
        out["fatal_error"] = fatal_error

    has_errors = bool(fatal_error) or any(
        bool((out.get(k) or {}).get("errors"))
        for k in ("tasks_to_bitable", "boards_to_bitable", "bitable_to_dida")
    )
    if args.notify or args.notify_always:
        if has_errors:
            out["notification"] = core.notify_feishu_failure(
                out, error_text=fatal_error, run_url=run_url
            )
        else:
            out["notification"] = core.notify_feishu_success(
                out, run_url=run_url, force=args.notify_always
            )

    if args.json:
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 1 if has_errors else 0
    if "tasks_to_bitable" in out:
        _print_stage("Stage 1A: Feishu Tasks -> Bitable", out["tasks_to_bitable"], args.limit)
    if "boards_to_bitable" in out:
        _print_stage("Stage 1B: Project Boards -> Bitable", out["boards_to_bitable"], args.limit)
    if "bitable_to_dida" in out:
        _print_stage("Stage 2: Bitable -> Dida365", out["bitable_to_dida"], args.limit)
    if fatal_error:
        print("FATAL ERROR:", fatal_error, file=sys.stderr)
    if "notification" in out:
        print("notification:", json.dumps(out["notification"], ensure_ascii=False))
    return 1 if has_errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
