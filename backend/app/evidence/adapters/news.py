"""The existing news/RSS pipeline expressed as an adapter. The RSS worker still crawls (feeds, robots, conditional GET,
article storage) and the article-processor still extracts and classifies; this adapter only defines how a stored
article becomes unified evidence, so the legacy mirror and future adapters share one contract. It cannot be run by the
adapter runner (it has no discovery of its own)."""

from __future__ import annotations

from app.evidence.adapters.base import AdapterSpec, Capabilities, Quota, RawDocument, SignalCandidate, SourceAdapter
from app.evidence.adapters.registry import register
from app.evidence.service import EvidenceDraft
from app.models import Article


class NewsRssAdapter(SourceAdapter):
    spec = AdapterSpec(
        key="news_rss", display_name="News / RSS (existing crawler)", version="1",
        capabilities=Capabilities(discover=False, fetch=False, extract_signals=False, incremental=True, access="internal",
                                  robots_required=False, source_types=("news_article", "press_release")),
        quota=Quota(max_requests_per_day=None, max_items_per_run=300), default_enabled=True,
        restriction_note="Crawled by rss-worker (SSRF-safe fetch, robots.txt, per-source configuration); not run here.")

    def normalize(self, raw: RawDocument) -> EvidenceDraft:
        raise NotImplementedError("use article_to_draft")

    def extract(self, draft: EvidenceDraft) -> list[SignalCandidate]:
        return []  # signals come from the existing classifier (article_signals), mirrored in app.evidence.legacy


def article_to_draft(article: Article, *, source_name: str | None, source_type: str | None, content_text: str | None,
                     migrated: bool) -> EvidenceDraft:
    """Stored article -> evidence. published_at stays None when the feed gave no date; observed_at is the crawl time."""
    parts = [article.title, article.summary or "", content_text or ""]
    return EvidenceDraft(
        source_type="press_release" if source_type == "press_release" else "news_article", adapter_key="news_rss",
        observed_text="\n".join(p for p in parts if p), title=article.title, external_id=None,
        canonical_url=article.normalized_url, published_at=article.published_at, observed_at=article.fetched_at,
        source_id=article.source_id, article_id=article.id, language=None,
        provenance={"adapter": "news_rss", "adapter_version": "1", "article_id": str(article.id),
                    "source_name": source_name, "feed_entry_id": article.external_id,
                    "full_text_included": bool(content_text), "mirrored_from_existing_article": migrated},
        meta={"processing_version": article.processing_version})


register(NewsRssAdapter())
