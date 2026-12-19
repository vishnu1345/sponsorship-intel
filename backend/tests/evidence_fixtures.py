"""SYNTHETIC multi-source fixtures for the MS1 evidence layer. Every record is invented: fictitious brands ("Zentrova",
"Brixel", ...), example.com URLs, handles prefixed `synthetic_`. They are marked is_synthetic=True so the database itself
(composite FKs, eligibility CHECK) keeps them away from real rows. Covers each source type the later phases will add."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from app.evidence.service import EvidenceDraft

T0 = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)
NOW = T0 + timedelta(days=3)

RECRUIT_TEXT = ("SYNTHETIC FIXTURE. Zentrova is looking for beauty creators with at least 10000 followers on Instagram "
                "in India to join the Zentrova creator program. Apply on our site. Contact hello@zentrova.example.com or +91 98765 43210.")
RECRUIT_QUOTE = "Zentrova is looking for beauty creators with at least 10000 followers on Instagram in India"


def draft(source_type: str, url: str, text: str, *, title: str | None = None, published: datetime | None = T0,
          observed: datetime = T0, adapter: str = "synthetic_test", synthetic: bool = True, **kw) -> EvidenceDraft:
    return EvidenceDraft(source_type=source_type, adapter_key=adapter, observed_text=text, title=title, canonical_url=url,
                         published_at=published, observed_at=observed, is_synthetic=synthetic,
                         provenance={"fixture": "SYNTHETIC", "adapter": adapter}, **kw)


FIXTURES: dict[str, dict] = {
    "recruitment_page": dict(source_type="creator_recruitment_page", url="https://zentrova.example.com/creators",
                             text=RECRUIT_TEXT, title="Zentrova creator program"),
    "video_description": dict(source_type="video_content", url="https://video.example.com/watch/synthetic-1",
                              text="SYNTHETIC FIXTURE. Paid partnership with Zentrova. #ad Use code SYNTH10 for the serum."),
    "ad_library": dict(source_type="ad_library", url="https://ads.example.com/library/synthetic-77",
                       text="SYNTHETIC FIXTURE. Zentrova is running ads for its new serum across Instagram."),
    "affiliate_page": dict(source_type="affiliate_page", url="https://zentrova.example.com/affiliates",
                           text="SYNTHETIC FIXTURE. Join the Zentrova affiliate program and earn 12 percent commission."),
    "job_posting": dict(source_type="job_posting", url="https://jobs.example.com/synthetic/influencer-marketing-manager",
                        text="SYNTHETIC FIXTURE. Zentrova is hiring an Influencer Marketing Manager to manage creator partnerships."),
    "creator_report": dict(source_type="creator_report", url="https://reports.example.com/synthetic/r1",
                           text="SYNTHETIC FIXTURE. Creator synthetic_ava reports a gifted collaboration with Zentrova in November."),
    "news": dict(source_type="news_article", url="https://synthetic-wire.example.com/zentrova-launch",
                 text="SYNTHETIC FIXTURE. Zentrova launches a serum and announces a campaign with creators.",
                 title="Zentrova launches serum"),
}


def fixture(name: str, **over) -> EvidenceDraft:
    f = FIXTURES[name] | {("url" if k == "canonical_url" else k): v for k, v in over.items()}
    return draft(f.pop("source_type"), f.pop("url"), f.pop("text"), **f)
