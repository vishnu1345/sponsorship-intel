"""Digest email rendering. Every dynamic value is HTML-escaped (brand names and event titles originate from
untrusted feeds); plain text is the primary part. Links are authenticated app pages (login required)."""

from __future__ import annotations

import uuid
from html import escape

SPONSORSHIP_CONFIRMED = "Sponsorship interest confirmed by a reviewer"
SPONSORSHIP_UNCONFIRMED = "Not confirmed: this is a brand signal, not a confirmed sponsorship offer"
SCORE_NOTE = "Scores rank relevance (0-100); they are not probabilities of sponsorship or revenue."


def item_url(base: str, lead_id: str | None) -> str | None:
    if not lead_id:
        return None
    try:
        return f"{base}/dashboard/opportunities/{uuid.UUID(str(lead_id))}"
    except ValueError:
        return None


def digest_url(base: str, digest_id: uuid.UUID) -> str:
    return f"{base}/dashboard/digests/{digest_id}"


def subject(count: int) -> str:
    return f"Your sponsorship digest: {count} new {'opportunity' if count == 1 else 'opportunities'}"


def render(base_url: str, digest_id: uuid.UUID, items: list[dict], unsubscribe_page_url: str) -> tuple[str, str, str]:
    """items: [{"snapshot": {...}, "lead_id": str | None}] in display order. Returns (subject, text, html)."""
    lines = ["Your sponsorship opportunities digest", ""]
    cards = []
    for n, it in enumerate(items, 1):
        s = it["snapshot"]
        url = item_url(base_url, it.get("lead_id"))
        status = SPONSORSHIP_CONFIRMED if s.get("sponsorship_confirmed") else SPONSORSHIP_UNCONFIRMED
        reason = s.get("reason") or "Matches your profile."
        lines += [f"{n}. {s['brand_name']}: {s['event_title']}", f"   Why: {reason}", f"   Sponsorship: {status}",
                  f"   Score: {s['score']:.0f}/100", f"   Details (sign in required): {url}" if url else "   (opportunity no longer available)",
                  ""]
        link = (f'<p><a href="{escape(url, quote=True)}">View details (sign in required)</a></p>' if url else
                "<p><em>This opportunity is no longer available.</em></p>")
        cards.append(
            f"<li style=\"margin-bottom:16px\"><strong>{escape(s['brand_name'])}</strong>: {escape(s['event_title'])}"
            f"<br>Why: {escape(reason)}<br>Sponsorship: {escape(status)}<br>Score: {escape(f'{s['score']:.0f}')}/100"
            f"{link}</li>")
    lines += [f"All digests: {digest_url(base_url, digest_id)}", "", SCORE_NOTE, "",
              "You receive this because you opted in to digest emails.",
              f"Unsubscribe: {unsubscribe_page_url}"]
    html = ("<!doctype html><html><body style=\"font-family:Arial,sans-serif;max-width:600px\">"
            "<h2>Your sponsorship opportunities digest</h2><ol>" + "".join(cards) + "</ol>"
            f"<p><a href=\"{escape(digest_url(base_url, digest_id), quote=True)}\">Open this digest</a></p>"
            f"<p style=\"color:#555;font-size:13px\">{escape(SCORE_NOTE)}</p>"
            "<p style=\"color:#555;font-size:13px\">You receive this because you opted in to digest emails. "
            f"<a href=\"{escape(unsubscribe_page_url, quote=True)}\">Unsubscribe</a></p></body></html>")
    return subject(len(items)), "\n".join(lines), html
