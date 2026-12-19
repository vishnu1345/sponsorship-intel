"""Internal recruitment-discovery CLI (nothing here is creator-visible).

  python -m app.recruitment plan                 # show the queries the next run would use (no network)
  python -m app.recruitment run [--max-searches N --max-fetches N --llm gemini|off]   # one budgeted run (adapter must be enabled)
  python -m app.recruitment findings [--availability active_campaign|evergreen|...] [--limit N] [--json]
  python -m app.recruitment finding <signal-id>  # full evidence + proposed eligibility
  python -m app.recruitment rejected             # recent rejected URLs with reasons
  python -m app.recruitment coverage             # query coverage per category
  python -m app.recruitment stats
  python -m app.recruitment enable|disable       # flips adapter_state (the master switch EVIDENCE_ADAPTERS_ENABLED still applies)
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import UTC, datetime


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m app.recruitment", description=__doc__.splitlines()[0])
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("plan")
    r = sub.add_parser("run")
    r.add_argument("--max-searches", type=int)
    r.add_argument("--max-fetches", type=int)
    r.add_argument("--llm", choices=("off", "gemini"))
    r.add_argument("--categories")
    f = sub.add_parser("findings")
    f.add_argument("--availability")
    f.add_argument("--limit", type=int, default=50)
    f.add_argument("--json", action="store_true")
    one = sub.add_parser("finding")
    one.add_argument("id")
    sub.add_parser("rejected")
    sub.add_parser("coverage")
    sub.add_parser("stats")
    sub.add_parser("usage")
    sub.add_parser("enable")
    sub.add_parser("disable")
    a = p.parse_args(argv)

    # CLI overrides become env before settings are read (settings are env-only and cached)
    if a.cmd == "run":
        for flag, env in ((a.max_searches, "RECRUITMENT_SEARCHES_PER_RUN"), (a.max_fetches, "RECRUITMENT_FETCHES_PER_RUN"),
                          (a.llm, "RECRUITMENT_LLM_PROVIDER"), (a.categories, "RECRUITMENT_CATEGORIES")):
            if flag is not None:
                os.environ[env] = str(flag)
    from app.recruitment.config import get_recruitment_settings

    try:
        st = get_recruitment_settings()
    except Exception as exc:
        print(f"configuration error: {type(exc).__name__}", file=sys.stderr)
        return 1
    if not st.database_url:
        print("DATABASE_URL is not set", file=sys.stderr)
        return 1
    from app.evidence.adapters.runner import set_enabled
    from app.models import AdapterState
    from app.recruitment import adapter as A
    from app.recruitment import queries as Q
    from app.recruitment import views
    from app.recruitment.runtime import build

    engine, sessions, runner, adapter, fetcher = build(st)
    try:
        if a.cmd == "plan":
            with sessions() as s:
                state = s.get(AdapterState, A.KEY)
            cov = (state.checkpoint if state else {}).get("coverage", {})
            demand = adapter._demand()
            planned = adapter.planned_queries(cov, datetime.now(UTC), demand)
            print(json.dumps({"demand_categories": [{"category": d.category, "aggregated": d.creators is not None} for d in demand],
                              "queries": [{"category": q.category, "intent": q.intent, "query": q.text} for q in planned]}, indent=2))
        elif a.cmd == "run":
            rep = runner.run(A.KEY)
            print(json.dumps({"status": rep.status, "reason": rep.reason, "metrics": rep.metrics}, indent=2, default=str))
            return 0 if rep.status in ("success", "partial", "skipped") else 1
        elif a.cmd == "findings":
            with sessions() as s:
                rows = views.findings(s, availability=a.availability, limit=max(1, min(a.limit, 500)))
            if a.json:
                print(json.dumps(rows, indent=2, default=str))
            for x in rows if not a.json else []:
                print(" | ".join(str(v) for v in (str(x["id"])[:8], x["signal_type"], x["subject_name"], x["identity_status"],
                                                  x["availability"], x["compensation_type"], x["evidence_quality"], x["url"])))
        elif a.cmd == "finding":
            with sessions() as s:
                out = views.finding(s, a.id)
            if out is None:
                print("not found", file=sys.stderr)
                return 1
            print(json.dumps(out, indent=2, default=str))
        elif a.cmd in ("rejected", "coverage"):
            with sessions() as s:
                state = s.get(AdapterState, A.KEY)
            cp = state.checkpoint if state else {}
            print(json.dumps(cp.get("rejected", []) if a.cmd == "rejected" else
                             {"per_category": Q.coverage_summary(cp.get("coverage", {}), st.geographies),
                              "queries": list(cp.get("coverage", {}).values())}, indent=2, default=str))
        elif a.cmd == "stats":
            with sessions() as s:
                print(json.dumps(views.stats(s), indent=2, default=str))
        elif a.cmd == "usage":
            from app.agents.llm.usage import usage_today

            with sessions() as s:
                print(json.dumps([row for row in usage_today(s) if row["purpose"] == "recruitment"],
                                 indent=2, default=str))
        else:
            with sessions() as s, s.begin():
                set_enabled(s, A.KEY, a.cmd == "enable", "recruitment cli")
            print(f"{A.KEY}: {a.cmd}d")
    finally:
        adapter.close()
        fetcher.close()
        engine.dispose()
    return 0


if __name__ == "__main__":
    sys.exit(main())
