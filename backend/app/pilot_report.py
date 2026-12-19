"""On-demand private-pilot report (database only; no emails, names or handles are printed).

    python -m app.pilot_report --hours 24      # also 48 / 72

Covers the window ending now: crawling, articles, processing, brands, events, leads per pilot creator (numbered,
never identified), research tasks and agent findings, digests and email delivery (provider acceptance is not inbox
receipt), failures, and Gemini usage against the local daily limits. Hosting consumption (CPU, memory, disk) is
printed by `deploy/pilot.sh report`, which runs this command and `docker stats` / `df`."""

from __future__ import annotations

import argparse
import sys

from sqlalchemy import text

from app.db import get_sessionmaker

SECTIONS: list[tuple[str, str]] = [
    ("crawl runs by status", "SELECT status, count(*) FROM crawl_runs WHERE started_at >= :t GROUP BY 1 ORDER BY 1"),
    ("articles stored", "SELECT 'new', count(*) FROM articles WHERE fetched_at >= :t"),
    ("article processing (new articles)",
     "SELECT processing_status, count(*) FROM articles WHERE fetched_at >= :t GROUP BY 1 ORDER BY 1"),
    ("brands registered by state",
     "SELECT discovery_method || '/' || verification_state, count(*) FROM brands WHERE created_at >= :t "
     "GROUP BY 1 ORDER BY 1"),
    ("brand links added", "SELECT link_method, count(*) FROM article_brands WHERE created_at >= :t GROUP BY 1"),
    ("events created by status", "SELECT status, count(*) FROM events WHERE created_at >= :t GROUP BY 1 ORDER BY 1"),
    ("events accepted and active now",
     "SELECT 'accepted', count(*) FROM events WHERE status = 'accepted' AND (expires_at IS NULL OR expires_at > now())"),
    ("leads per pilot creator (new in window / active now)", """
        SELECT 'pilot creator ' || row_number() OVER (ORDER BY u.created_at),
               (SELECT count(*) FROM leads l WHERE l.creator_id = p.id AND l.created_at >= :t) || ' new / ' ||
               (SELECT count(*) FROM leads l WHERE l.creator_id = p.id AND l.status = 'active') || ' active'
        FROM users u JOIN creator_profiles p ON p.user_id = u.id WHERE u.is_pilot AND NOT u.is_synthetic"""),
    ("non-pilot accounts (should be 0 in the pilot database)",
     "SELECT 'synthetic', count(*) FILTER (WHERE is_synthetic) FROM users UNION ALL "
     "SELECT 'not pilot', count(*) FILTER (WHERE NOT is_pilot AND NOT is_synthetic) FROM users"),
    ("research tasks by kind/status",
     "SELECT kind || '/' || status, count(*) FROM research_tasks WHERE finished_at >= :t GROUP BY 1 ORDER BY 1"),
    ("agent findings by status (routed = sent to the automatic pipeline)",
     "SELECT status, count(*) FROM discovery_candidates WHERE created_at >= :t GROUP BY 1 ORDER BY 1"),
    ("agent runs (runs / tool calls / input tokens)",
     "SELECT status, count(*) || ' / ' || COALESCE(sum(tool_call_count), 0) || ' / ' || COALESCE(sum(input_tokens), 0) "
     "FROM agent_runs WHERE started_at >= :t GROUP BY 1 ORDER BY 1"),
    ("digests (opportunity digests / status-only emails)",
     "SELECT CASE WHEN item_count > 0 THEN 'with opportunities' ELSE 'status only' END, count(*) FROM digests "
     "WHERE created_at >= :t GROUP BY 1"),
    ("email deliveries by status (sent = accepted by the provider, not confirmed inbox receipt)",
     "SELECT status || COALESCE(' (' || error_code || ')', ''), count(*) FROM notification_deliveries "
     "WHERE channel = 'email' AND created_at >= :t GROUP BY 1 ORDER BY 1"),
    ("failures", """
        SELECT 'articles failed processing', count(*) FROM articles WHERE processing_status = 'failed' AND fetched_at >= :t
        UNION ALL SELECT 'crawl runs failed', count(*) FROM crawl_runs WHERE status = 'failed' AND started_at >= :t
        UNION ALL SELECT 'research tasks failed', count(*) FROM research_tasks WHERE status = 'failed' AND finished_at >= :t
        UNION ALL SELECT 'email outbox failed', count(*) FROM notification_outbox WHERE status = 'failed' AND created_at >= :t
        UNION ALL SELECT 'matching requests failed', count(*) FROM creator_match_requests WHERE status = 'failed'
                                                                                       AND requested_at >= :t"""),
    ("Gemini usage by day/purpose (requests, tokens in/out, failures, rate-limited, local refusals)",
     "SELECT day || ' ' || purpose || ' ' || model, requests || ' req, ' || input_tokens || '/' || output_tokens || "
     "' tok, ' || failures || ' fail, ' || rate_limited || ' 429, ' || quota_refusals || ' refused' "
     "FROM llm_usage WHERE day >= (:t AT TIME ZONE 'America/Los_Angeles')::date ORDER BY day, purpose"),
]


def report(hours: int) -> str:
    lines = [f"Pilot report: last {hours} h"]
    with get_sessionmaker()() as s:
        start = s.scalar(text("SELECT now() - make_interval(hours => :h)"), {"h": hours})
        lines.append(f"window start (UTC): {start:%Y-%m-%d %H:%M}")
        for title, sql in SECTIONS:
            try:
                rows = s.execute(text(sql), {"t": start}).all()
            except Exception as exc:  # noqa: BLE001 - one broken section must not hide the rest
                s.rollback()
                rows = [("error", type(exc).__name__)]
            lines.append(f"\n{title}:")
            lines += [f"  {k}: {v}" for k, v in rows] or ["  (none)"]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m app.pilot_report", description=__doc__.splitlines()[0])
    p.add_argument("--hours", type=int, default=24, choices=range(1, 24 * 14 + 1), metavar="HOURS")
    print(report(p.parse_args(argv).hours))
    return 0


if __name__ == "__main__":
    sys.exit(main())
