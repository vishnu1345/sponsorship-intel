"""Idempotent article persistence.

Each candidate is inserted with INSERT ... ON CONFLICT (normalized_url) DO NOTHING inside its
own SAVEPOINT, so: repeated runs and concurrent writers never create duplicates (the unique
constraint is the arbiter, not an existence check); an existing article is never overwritten;
and one row the database rejects does not discard the other rows of the feed.
"""

import logging
import uuid
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import DataError, IntegrityError
from sqlalchemy.orm import Session

from app.crawler.logfmt import kv
from app.crawler.normalize import ArticleCandidate
from app.models import Article

logger = logging.getLogger("app.crawler.store")


@dataclass
class InsertCounts:
    inserted: int = 0
    duplicates: int = 0
    rejected: int = 0


def insert_articles(session: Session, source_id: uuid.UUID, candidates: list[ArticleCandidate],
                    fetched_at: datetime) -> InsertCounts:
    counts = InsertCounts()
    for c in candidates:
        stmt = (
            pg_insert(Article)
            .values(id=uuid.uuid4(), source_id=source_id, title=c.title, summary=c.summary, url=c.url,
                    normalized_url=c.normalized_url, external_id=c.external_id, published_at=c.published_at,
                    content_hash=c.content_hash, fetched_at=fetched_at)
            .on_conflict_do_nothing(constraint="uq_articles_normalized_url")
            .returning(Article.id)
        )
        try:
            with session.begin_nested():
                inserted = session.execute(stmt).first() is not None
        except (IntegrityError, DataError) as exc:
            counts.rejected += 1
            logger.warning(kv("crawl.store.rejected", source_id=source_id, error=type(exc.orig).__name__))
            continue
        if inserted:
            counts.inserted += 1
        else:
            counts.duplicates += 1
    return counts
