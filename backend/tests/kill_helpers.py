"""Child process for the Phase 15D kill/restart test: claims real work in the isolated _test database, commits part
of its side effects, then blocks until the parent SIGKILLs it. Never run directly against a non-_test database."""

from __future__ import annotations

import os
import sys
import time
from urllib.parse import urlsplit

import httpx

if not urlsplit(os.environ["DATABASE_URL"]).path.endswith("_test"):
    raise SystemExit("refusing: DATABASE_URL is not a _test database")

PAGES = ("https://press.example.net/2026/12/kestrel-creators", "https://press.example.net/2026/12/kestrel-ambassadors")


def matching() -> None:
    from app.matching.requests import process_due
    from app.matching.service import MATCHING_LOCK_KEY
    from app.matching.settings import MatchingSettings
    from tests.matching_helpers import matcher

    svc = matcher()
    original = svc.run

    def run_then_hang(**kw):
        report = original(**kw)  # leads are written and committed ...
        print("EFFECTS_COMMITTED", flush=True)
        time.sleep(300)  # ... but the request is never finished: the parent kills us here
        return report

    svc.run = run_then_hang
    process_due(svc.sessions.kw["bind"], svc.sessions, svc,
                MatchingSettings(database_url=os.environ["DATABASE_URL"]), MATCHING_LOCK_KEY)


def research() -> None:
    from tests.test_phase15c import research as make_service

    from tests.test_phase15d import kill_pages, kill_search

    pages = kill_pages()

    def handler(request):
        if str(request.url) == PAGES[1]:
            print("EFFECTS_COMMITTED", flush=True)  # the first page is ingested; hang on the second fetch
            time.sleep(300)
        html = pages.get(str(request.url))
        return httpx.Response(200, text=html, headers={"content-type": "text/html"}) if html else httpx.Response(404)

    svc = make_service(kill_search(), handler, research_fetches_per_task=4)
    svc.run_task(svc.claim())


if __name__ == "__main__":
    {"matching": matching, "research": research}[sys.argv[1]]()
