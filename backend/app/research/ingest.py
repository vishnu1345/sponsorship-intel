"""Turn a fetched public page into a normal article (so 15A discovery and 15B signals process it).

The page's publisher gets a research-origin source (inactive: never crawled, only a provenance container) unless
a registered source already covers that domain. Content is stored as article_contents so the full text is used.
Idempotent: the article's normalized URL is unique."""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.crawler.content import store_page_contents
from app.crawler.normalize import content_hash
from app.crawler.store import insert_articles
from app.normalization import canonical_domain, normalize_url


def source_for_domain(s: Session, domain: str) -> uuid.UUID:
    for sid, homepage in s.execute(text("SELECT id, homepage_url FROM sources ORDER BY is_active DESC, created_at")):
        try:
            if canonical_domain(normalize_url(homepage)) == domain:
                return sid
        except ValueError:
            continue
    sid = s.execute(text("""
        INSERT INTO sources (id, name, homepage_url, source_type, source_url, normalized_source_url, priority,
                             is_active, origin, crawl_config, description)
        VALUES (:id, :name, :home, 'news_website', :home, :norm, 10, false, 'research',
                CAST('{"research_ingest": true, "fetch_full_text": false}' AS jsonb),
                'Pages found by research tasks (not crawled)')
        ON CONFLICT ON CONSTRAINT uq_sources_type_url DO UPDATE SET updated_at = sources.updated_at
        RETURNING id
    """), {"id": uuid.uuid4(), "name": f"{domain} (research)"[:200], "home": f"https://{domain}/",
           "norm": f"{domain}/"}).scalar_one()
    return sid


def ingest_page(s: Session, url: str, page, now: datetime) -> tuple[uuid.UUID | None, bool]:
    """(article_id, created). Caller commits."""
    from app.crawler.normalize import ArticleCandidate

    normalized = normalize_url(url)
    existing = s.execute(text("SELECT id FROM articles WHERE normalized_url = :u"), {"u": normalized}).scalar()
    if existing:
        return existing, False
    title = (page.title or "").strip()[:500]
    if not title:
        return None, False
    summary = (page.description or "").strip()[:2000] or None
    source_id = source_for_domain(s, canonical_domain(normalized))
    cand = ArticleCandidate(title=title, summary=summary, url=url[:2000], normalized_url=normalized,
                            external_id=None, published_at=page.published_at, content_hash=content_hash(title, summary))
    counts = insert_articles(s, source_id, [cand], now)
    if not counts.inserted:
        return None, False
    store_page_contents(s, {normalized: page}, now)
    article_id = s.execute(text("SELECT id FROM articles WHERE normalized_url = :u"), {"u": normalized}).scalar()
    return article_id, True
