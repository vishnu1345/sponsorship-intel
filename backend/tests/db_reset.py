"""Resets a *_test database to an empty, deterministic state (shared by pytest and the e2e fixture loader)."""

from sqlalchemy import Engine, text


def reset_database(engine: Engine) -> None:
    with engine.begin() as conn:
        conn.execute(text(
            "TRUNCATE creator_profiles, notes, users, brand_aliases, brand_classifications, brands, "
            "source_industries, articles, crawl_runs, source_crawl_state, sources, article_embeddings, "
            "article_duplicate_links, article_entities, article_brands, events, event_articles, "
            "discovery_evidence, discovery_candidates, agent_tool_calls, agent_runs, "
            "brand_niches, niches, brand_embeddings, niche_embeddings, event_embeddings, event_intent_scores, "
            "creator_niches, creator_embeddings, leads, lead_feedback, matching_runs, brand_contacts, "
            "creator_brand_relationships, crm_status_history, creator_brand_notes, notification_preferences, digests, "
            "digest_items, notification_deliveries, notification_outbox, notifications, pitches, admin_audit_log, admin_jobs, "
            "article_signals, event_decisions, article_contents, research_tasks, brand_merges, creator_match_requests, brand_candidates, brand_candidate_mentions, brand_discovery_decisions, brand_enrichments, inference_cache, "
            "pipeline_state, llm_usage, evidence_records, sponsorship_signals, signal_evidence, observed_creators, "
            "creator_platform_identities, brand_creator_relationships, relationship_evidence, adapter_state, adapter_runs, youtube_quota, youtube_removals "
            "RESTART IDENTITY CASCADE"
        ))
        # brand_taxonomy_terms is migration-managed reference data: never truncated.
        # embedding_versions: back to the migration's rows, plus the deterministic test version (the hashing
        # embedder of tests/processing_helpers.py) as the ACTIVE one, so tests never need a real model.
        conn.execute(text("DELETE FROM embedding_versions WHERE id NOT IN (1, 2)"))
        conn.execute(text("UPDATE embedding_versions SET status = 'retired', retired_at = now() WHERE id = 1"))
        conn.execute(text("UPDATE embedding_versions SET status = 'candidate', activated_at = NULL, retired_at = NULL, "
                          "duplicate_similarity_threshold = NULL, event_similarity_threshold = NULL WHERE id = 2"))
        conn.execute(text(
            "INSERT INTO embedding_versions (id, key, model_name, model_revision, dimensions, status, "
            "duplicate_similarity_threshold, event_similarity_threshold, activated_at, notes) "
            "VALUES (50, 'test-hashing', 'test/hashing-bow', 'test-rev-1', 384, 'active', 0.95, 0.75, now(), "
            "'deterministic test double')"))
