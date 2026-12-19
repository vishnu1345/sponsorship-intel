"""Expire API data and all copies owned by this adapter."""

from datetime import timedelta
from hashlib import sha256
from uuid import UUID

from sqlalchemy import delete, select, text
from sqlalchemy.dialects.postgresql import insert

from app.models import EvidenceRecord, YouTubeRemoval

KEY = "youtube_sponsorship"
RETENTION = timedelta(days=28)
REFRESH = timedelta(days=14)


def channel_digest(channel):
    return sha256(channel.encode()).hexdigest()


def delete_evidence(s, query):
    ids = list(s.scalars(query))
    if not ids:
        return
    # A stale or withdrawn channel must not leave its API-sourced creator identity behind.
    channel_rows = s.execute(select(EvidenceRecord.meta["channel_id"].astext, EvidenceRecord.is_synthetic)
        .where(EvidenceRecord.id.in_(ids), EvidenceRecord.meta["kind"].astext == "channel")).all()
    for channel, synthetic in channel_rows:
        ids.extend(s.scalars(select_evidence(synthetic).where(EvidenceRecord.meta["channel_id"].astext == channel)))
    ids = list(set(ids))
    relationships = s.execute(text("SELECT DISTINCT relationship_id FROM relationship_evidence WHERE evidence_id = ANY(:ids)"),
                              {"ids": ids}).scalars().all()
    creators = [UUID(value) for value in s.scalars(select(EvidenceRecord.meta["owned_creator"].astext)
                .where(EvidenceRecord.id.in_(ids))) if value]
    s.execute(delete(EvidenceRecord).where(EvidenceRecord.id.in_(ids)))
    s.execute(text("""
        DELETE FROM sponsorship_signals g WHERE g.topic_key LIKE 'youtube:%'
        AND NOT EXISTS (SELECT 1 FROM signal_evidence l WHERE l.signal_id = g.id)
    """))
    s.execute(text("""
        UPDATE brand_creator_relationships r SET observation_count = t.n, first_observed_at = t.first_seen,
            last_observed_at = t.last_seen
        FROM (SELECT relationship_id, count(*) n, min(observed_at) first_seen, max(observed_at) last_seen
              FROM relationship_evidence WHERE relationship_id = ANY(:ids) GROUP BY relationship_id) t
        WHERE r.id = t.relationship_id
    """), {"ids": relationships})
    s.execute(text("""
        DELETE FROM brand_creator_relationships r WHERE r.id = ANY(:ids)
        AND NOT EXISTS (SELECT 1 FROM relationship_evidence l WHERE l.relationship_id = r.id)
    """), {"ids": relationships})
    s.execute(text("""
        DELETE FROM observed_creators c
        USING creator_platform_identities i
        WHERE c.id = i.observed_creator_id AND c.id = ANY(CAST(:creators AS uuid[])) AND i.platform='youtube'
          AND i.profile_url LIKE 'https://www.youtube.com/channel/%'
          AND NOT EXISTS (SELECT 1 FROM evidence_records e WHERE e.adapter_key = :key
                          AND e.meta->>'channel_id' = i.platform_account_id
                          AND e.is_synthetic = c.is_synthetic)
          AND NOT EXISTS (SELECT 1 FROM brand_creator_relationships r WHERE r.observed_creator_id = c.id)
          AND NOT EXISTS (SELECT 1 FROM creator_platform_identities j
                          WHERE j.observed_creator_id = c.id AND j.id <> i.id)
    """), {"key": KEY, "creators": creators})


def select_evidence(synthetic):
    return select(EvidenceRecord.id).where(EvidenceRecord.adapter_key == KEY, EvidenceRecord.is_synthetic == synthetic)


def prune(s, now, synthetic=False):
    delete_evidence(s, select_evidence(synthetic).where(EvidenceRecord.last_observed_at <= now - RETENTION))


def remove_channel(s, channel):
    s.execute(insert(YouTubeRemoval).values(channel_digest=channel_digest(channel)).on_conflict_do_nothing())
    delete_evidence(s, select_evidence(False).where(EvidenceRecord.meta["channel_id"].astext == channel))
