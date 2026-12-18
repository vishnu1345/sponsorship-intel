"""Deterministic personalized pitch template, used when local inference is unavailable (or the creator asks for it).
It only places facts from the context into fixed sentences; it never states anything the context does not support."""

from __future__ import annotations

from app.pitches.prompt import PitchDraft

TEMPLATE_VERSION = "template-v1"


def _join(items: list[str]) -> str:
    items = [i for i in items if i]
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + " and " + items[-1] if items else ""


def render(ctx: dict) -> PitchDraft:
    c, b, e = ctx["creator"], ctx["brand"], ctx["event"]
    dept = ctx["contact_department"]["label"] if ctx["contact_department"] else None
    greeting = f"Hello {b['name']} {dept} team," if dept else f"Hello {b['name']} team,"

    if ctx["evidence"]:
        ev = ctx["evidence"][0]
        src = f" ({ev['source']})" if ev["source"] else ""
        opening = f"I came across the recent news about {e['title']}{src} and wanted to reach out."
    else:
        opening = f"I noticed {b['name']}'s recent activity around {e['title']} and wanted to reach out."

    focus = _join(c["niches"] or c["categories"])
    intro = f"I'm {c['name']}, a creator on Instagram focused on {focus}." if focus else f"I'm {c['name']}, a creator on Instagram."
    if c["audience_size"]:
        intro += f" My account has about {c['audience_size']:,} followers."
    if c["content_description"]:
        intro += f" {c['content_description']}"

    if ctx["alignment"]:
        fit = f"I think there is a natural fit with {b['name']}: {ctx['alignment'][0]}"
    elif b["industries"]:
        fit = f"My content and {b['name']}'s work in {_join(b['industries'])} seem like a natural fit."
    else:
        fit = f"My audience and {b['name']}'s work seem like they could be a good fit."

    idea = (f"If it is useful, I would be glad to propose a simple collaboration around {e['title']}, such as a "
            f"short-form post or story series, shaped around what {b['name']} is aiming for.")
    cta = "Would you be open to a short conversation about whether this could work? I'm happy to share examples of my content."
    body = "\n\n".join([greeting, f"{opening} {intro}", f"{fit} {idea}", cta, f"Best regards,\n{c['name']}"])
    return PitchDraft(subject=f"Collaboration idea: {c['name']} x {b['name']}"[:120], body=body[:1800])
