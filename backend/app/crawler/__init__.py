"""Deterministic RSS/Atom crawl pipeline (Phase 5).

Stages, each independently testable:
  netsafe   - SSRF guard: URL policy, public-address DNS validation, pinned connections
  fetch     - HTTP fetching: timeouts, retries/backoff, 429/Retry-After, conditional GET, size limits
  robots    - robots.txt policy (RFC 9309) per origin
  parse     - feedparser over bytes (never lets feedparser fetch anything)
  normalize - text / URL / date normalization, content hash
  store     - idempotent persistence (INSERT ... ON CONFLICT DO NOTHING)
  service   - per-source orchestration, crawl state, run history, cycle advisory lock
Independent of FastAPI request handlers. Entry point: app.workers.rss_worker.
"""
